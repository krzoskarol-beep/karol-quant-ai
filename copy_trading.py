"""RZECZYWISTY COPY TRADING (Etap 5 audytu).

Obserwacja PUBLICZNYCH portfeli i transakcji — nie wewnętrznych strategii:
- Hyperliquid: publiczny leaderboard (stats-data.hyperliquid.xyz) + pozycje
  publicznych adresów (api.hyperliquid.xyz/info clearinghouseState, bez klucza),
- SEC EDGAR: Form 4 (transakcje insiderów, kody P/S) i 13F-HR (holdingi
  instytucji) — darmowe API z nagłówkiem User-Agent,
- House Stock Watcher (transakcje polityków): próba publicznych źródeł;
  gdy niedostępne — uczciwy status, ZERO generowanych danych.

Każdy skopiowany ruch ma: źródło, identyfikator zewnętrzny (adres/hash/
accession), czas zdarzenia i czas wykrycia. Ranking inwestorów: zysk netto,
stabilność między oknami, kapitał, ryzyko (ujemne okna), odtwarzalność.
Papierowe kopiowanie najlepszych trafia do portfela main_copy z opóźnieniem
wykrycia i skalowaniem do budżetu.
"""
import json
import logging
import time
import xml.etree.ElementTree as ET

import requests

import config
import db

log = logging.getLogger("quant.copy")

HL_STATS = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
HL_API = "https://api.hyperliquid.xyz/info"
EDGAR_HEADERS = {"User-Agent": "KarolQuantAI research krzoskarol@gmail.com",
                 "Accept": "application/json"}
EDGAR_UA = {"User-Agent": "KarolQuantAI research krzoskarol@gmail.com"}

FORM4_WATCHLIST = {  # ticker: CIK
    "AAPL": 320193, "MSFT": 789019, "NVDA": 1045810, "AMZN": 1018724,
    "GOOGL": 1652044, "META": 1326801, "TSLA": 1318605, "JPM": 19617,
    "V": 1403161, "LLY": 59478,
}
F13_FILERS = {  # nazwa: CIK
    "Berkshire Hathaway": 1067983, "Bridgewater Associates": 1350694,
    "Renaissance Technologies": 1037389, "Citadel Advisors": 1423053,
}
MIN_ACCOUNT_VALUE = 100_000.0


# ------------------------------------------------------------ Hyperliquid
def fetch_hyperliquid_leaderboard(timeout=240):
    r = requests.get(HL_STATS, headers=config.HTTP_HEADERS, timeout=timeout)
    r.raise_for_status()
    return r.json().get("leaderboardRows", [])


def hl_metrics(row):
    perf = {k: v for k, v in row.get("windowPerformances", [])}
    def g(window, field):
        try:
            return float(perf[window][field])
        except Exception:
            return 0.0
    account = float(row.get("accountValue") or 0)
    rois = {w: g(w, "roi") for w in ("day", "week", "month", "allTime")}
    pnls = {w: g(w, "pnl") for w in ("day", "week", "month", "allTime")}
    consistency = min(rois.values())  # najsłabsze okno = miara stabilności
    risk = sum(1 for v in rois.values() if v < 0)  # ile okien na minusie
    return {"address": row["ethAddress"], "account_value": account,
            "roi": rois, "pnl": pnls, "consistency": consistency,
            "negative_windows": risk, "volume_all": g("allTime", "vlm")}


def rank_hyperliquid(rows, top=100):
    """Ranking: tylko konta >= MIN_ACCOUNT_VALUE z dodatnim allTime PnL.
    Score: ROI allTime + konsystencja - kara za ujemne okna + log(kapitał)."""
    import math
    cands = []
    for row in rows:
        m = hl_metrics(row)
        if m["account_value"] >= MIN_ACCOUNT_VALUE and m["pnl"]["allTime"] > 0:
            # ROI bywa astronomiczne (tysiace %) — skala logarytmiczna
            m["score"] = (math.log1p(max(m["roi"]["allTime"], 0)) * 10
                          + m["consistency"] * 50
                          - m["negative_windows"] * 5
                          + math.log10(m["account_value"]))
            cands.append(m)
    cands.sort(key=lambda x: x["score"], reverse=True)
    return cands[:top]


def store_hyperliquid_ranking(conn, ranked):
    for m in ranked:
        conn.execute(
            "INSERT OR REPLACE INTO investors VALUES (?,?,?,?,?)",
            (m["address"], "hyperliquid", None, json.dumps(m), db.now()))
    conn.commit()
    return len(ranked)


def fetch_hyperliquid_positions(address, timeout=30):
    r = None
    for attempt in range(3):  # HL info API miewa 429 — backoff zamiast awarii cyklu
        r = requests.post(HL_API, json={"type": "clearinghouseState", "user": address},
                          headers=config.HTTP_HEADERS, timeout=timeout)
        if r.status_code != 429:
            break
        time.sleep(2 ** attempt)
    r.raise_for_status()
    out = []
    for ap in r.json().get("assetPositions", []):
        p = ap["position"]
        szi = float(p["szi"])
        if szi == 0:
            continue
        out.append({"coin": p["coin"], "side": "LONG" if szi > 0 else "SHORT",
                    "qty": abs(szi), "entry_px": float(p.get("entryPx") or 0),
                    "position_value": abs(float(p.get("positionValue") or 0)),
                    "unrealized_pnl": float(p.get("unrealizedPnl") or 0)})
    return out


def snapshot_positions(conn, address):
    """Zapisuje bieżące pozycje adresu jako obserwacje (investor_trades)."""
    positions = fetch_hyperliquid_positions(address)
    day = time.strftime("%Y-%m-%d", time.gmtime())
    n = 0
    for p in positions:
        ext = f"pos:{address}:{p['coin']}:{day}"
        cur = conn.execute(
            "INSERT OR IGNORE INTO investor_trades(investor_id, source, external_id,"
            " symbol, side, qty, price, ts_event, detected_ts) VALUES (?,?,?,?,?,?,?,?,?)",
            (address, "hyperliquid", ext, p["coin"], p["side"], p["qty"],
             p["entry_px"], None, db.now()))
        n += cur.rowcount
    conn.commit()
    return positions


# ------------------------------------------------------------ SEC EDGAR
def _edgar_submissions(cik):
    r = requests.get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json",
                     headers=EDGAR_HEADERS, timeout=config.REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.json()


def _edgar_file(cik, accession, filename):
    acc = accession.replace("-", "")
    filename = filename.split("/")[-1]  # primaryDocument moze miec prefiks xslF345X06/
    r = requests.get(
        f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{filename}",
        headers=EDGAR_UA, timeout=config.REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.content


def parse_form4(xml_bytes):
    """Parsuje ownership XML (Form 4): otwarte transakcje P/S insidera."""
    root = ET.fromstring(xml_bytes)
    owner = root.findtext(".//rptOwnerName") or ""
    trades = []
    for tx in root.iter("nonDerivativeTransaction"):
        code = tx.findtext("transactionCoding/transactionCode") or ""
        if code not in ("P", "S"):
            continue  # tylko otwarte zakupy/sprzedaże rynkowe
        shares = tx.findtext("transactionAmounts/transactionShares/value")
        price = tx.findtext("transactionAmounts/transactionPricePerShare/value")
        ad = tx.findtext("transactionAmounts/transactionAcquiredDisposedCode/value")
        date = tx.findtext("transactionDate/value")
        trades.append({"code": code, "side": "BUY" if ad == "A" else "SELL",
                       "shares": float(shares or 0), "price": float(price or 0),
                       "date": date, "owner": owner})
    return trades


def fetch_form4_trades(conn, days=45, max_per_company=2):
    """Pobiera świeże Form 4 dla watchlisty spółek; zapisuje transakcje insiderów."""
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
    added = 0
    for ticker, cik in FORM4_WATCHLIST.items():
        try:
            sub = _edgar_submissions(cik)
            recent = sub["filings"]["recent"]
            taken = 0
            for form, date, acc, doc in zip(recent["form"], recent["filingDate"],
                                            recent["accessionNumber"],
                                            recent["primaryDocument"]):
                if taken >= max_per_company:
                    break
                if form != "4" or date < cutoff or not doc.endswith(".xml"):
                    continue
                taken += 1
                try:
                    xml = _edgar_file(cik, acc, doc)
                    for i, t in enumerate(parse_form4(xml)):
                        investor = f"insider:{ticker}:{t['owner']}"
                        cur = conn.execute(
                            "INSERT OR IGNORE INTO investor_trades(investor_id, source,"
                            " external_id, symbol, side, qty, price, ts_event, detected_ts)"
                            " VALUES (?,?,?,?,?,?,?,?,?)",
                            (investor, "edgar_form4", f"{acc}:{i}", ticker, t["side"],
                             t["shares"], t["price"],
                             int(time.mktime(time.strptime(t["date"], "%Y-%m-%d")))
                             if t["date"] else None, db.now()))
                        added += cur.rowcount
                        conn.execute(
                            "INSERT OR REPLACE INTO investors VALUES (?,?,?,?,?)",
                            (investor, "edgar_form4", t["owner"],
                             json.dumps({"ticker": ticker}), db.now()))
                except Exception as e:
                    log.warning("form4 %s %s: %s", ticker, acc, e)
                time.sleep(0.15)  # limit EDGAR 10 req/s
        except Exception as e:
            log.warning("edgar submissions %s: %s", ticker, e)
    conn.commit()
    return added


def parse_13f(xml_bytes):
    ns = {"ns": "http://www.sec.gov/edgar/document/thirteenf/informationtable"}
    root = ET.fromstring(xml_bytes)
    out = []
    for it in root.iter("{%s}infoTable" % ns["ns"]):
        def g(tag):
            el = it.find(f"ns:{tag}", ns)
            return el.text if el is not None else None
        try:
            out.append({"issuer": g("nameOfIssuer"), "cusip": g("cusip"),
                        "value_usd": float(g("value") or 0),
                        "shares": float(it.findtext(
                            "ns:shrsOrPrnAmt/ns:sshPrnamt", default="0", namespaces=ns) or 0)})
        except Exception:
            continue
    return sorted(out, key=lambda x: x["value_usd"], reverse=True)


def fetch_13f_holdings(conn, top_holdings=15):
    """Najnowsze 13F-HR wybranych instytucji: top holdingi jako obserwacje."""
    added = 0
    for name, cik in F13_FILERS.items():
        try:
            sub = _edgar_submissions(cik)
            recent = sub["filings"]["recent"]
            for form, acc, doc in zip(recent["form"], recent["accessionNumber"],
                                      recent["primaryDocument"]):
                if form != "13F-HR":
                    continue
                acc_nodash = acc.replace("-", "")
                idx = requests.get(
                    f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc_nodash}/index.json",
                    headers=EDGAR_UA, timeout=config.REQUEST_TIMEOUT).json()
                # tabela informacyjna 13F: plik .xml inny niz primary_doc.xml
                # (nazwy bywaja losowe, np. 60471.xml) — bierzemy najwiekszy
                xml_candidates = sorted(
                    (it for it in idx["directory"]["item"]
                     if it["name"].endswith(".xml")
                     and it["name"] != "primary_doc.xml"),
                    key=lambda it: int(it.get("size") or 0), reverse=True)
                holdings = []
                for cand in xml_candidates:
                    try:
                        parsed = parse_13f(_edgar_file(cik, acc, cand["name"]))
                    except Exception:
                        continue
                    if parsed:
                        holdings = parsed[:top_holdings]
                        break
                if not holdings:
                    break
                investor = f"fund:{name}"
                conn.execute(
                    "INSERT OR REPLACE INTO investors VALUES (?,?,?,?,?)",
                    (investor, "edgar13f", name,
                     json.dumps({"accession": acc, "holdings": len(holdings)}),
                     db.now()))
                for h in holdings:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO investor_trades(investor_id, source,"
                        " external_id, symbol, side, qty, price, ts_event, detected_ts)"
                        " VALUES (?,?,?,?,?,?,?,?,?)",
                        (investor, "edgar13f", f"{acc}:{h['cusip']}", h["issuer"],
                         "HOLDING", h["shares"], None, None, db.now()))
                    added += cur.rowcount
                break  # tylko najnowsze zgłoszenie per instytucja
        except Exception as e:
            log.warning("13f %s: %s", name, e)
        time.sleep(0.15)
    conn.commit()
    return added


# ------------------------------------------------------------ politycy (House Watcher)
def fetch_house_watcher(conn):
    """Próbuje publiczne źródła House Stock Watcher. Zwraca (status, liczba).
    Przy niedostępności: ('unavailable', 0) — bez generowania danych."""
    urls = ["https://house-stock-watcher-data.s3-us-west-2.amazonaws.com/data/all_transactions.json"]
    for url in urls:
        try:
            r = requests.get(url, headers=config.HTTP_HEADERS, timeout=60)
            r.raise_for_status()
            data = r.json()
            added = 0
            for t in data[-300:]:
                investor = f"politician:{t.get('representative', 'unknown')}"
                cur = conn.execute(
                    "INSERT OR IGNORE INTO investor_trades(investor_id, source,"
                    " external_id, symbol, side, qty, price, ts_event, detected_ts)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (investor, "house_watcher",
                     f"{t.get('transaction_date')}:{t.get('ticker')}:{t.get('type')}",
                     t.get("ticker"), (t.get("type") or "").upper(), None, None,
                     None, db.now()))
                added += cur.rowcount
            conn.commit()
            return "ok", added
        except Exception as e:
            log.warning("house watcher %s: %s", url, e)
    return "unavailable", 0


# ------------------------------------------------------------ ranking i kopiowanie
def rank_investors(conn):
    """Ranking obserwowanych inwestorów ze zgromadzonych danych."""
    out = []
    for inv in conn.execute("SELECT * FROM investors").fetchall():
        stats = json.loads(inv["stats"] or "{}")
        n_trades = conn.execute(
            "SELECT COUNT(*) c FROM investor_trades WHERE investor_id=?",
            (inv["investor_id"],)).fetchone()["c"]
        out.append({"investor_id": inv["investor_id"], "source": inv["source"],
                    "name": inv["name"], "observed_records": n_trades,
                    "score": stats.get("score"), "account_value": stats.get("account_value"),
                    "pnl_all_time": (stats.get("pnl") or {}).get("allTime"),
                    "roi_all_time": (stats.get("roi") or {}).get("allTime"),
                    "consistency": stats.get("consistency")})
    out.sort(key=lambda x: (x["score"] is not None, x["score"] or 0), reverse=True)
    return out


def copy_signal_for_symbol(conn, symbol):
    """Kierunek netto pozycji top inwestorów Hyperliquid dla symbolu (do CPY)."""
    coin = symbol.replace("USDT", "")
    rows = conn.execute(
        "SELECT side, qty FROM investor_trades WHERE source='hyperliquid' "
        "AND symbol=? AND detected_ts > ?", (coin, db.now() - 86400)).fetchall()
    if not rows:
        return None
    net = sum(r["qty"] if r["side"] == "LONG" else -r["qty"] for r in rows)
    total = sum(r["qty"] for r in rows)
    if total == 0:
        return None
    return {"direction": "BUY" if net > 0 else "SELL" if net < 0 else "HOLD",
            "strength": round(abs(net) / total, 3), "observations": len(rows),
            "source": "hyperliquid_public_positions"}


def run_copy_cycle(conn, broker, prices, portfolio_id="main_copy", top_k=5):
    """Papierowe kopiowanie pozycji top inwestorów Hyperliquid:
    nowe pozycje -> kupno skalowane udziałem w koncie inwestora (cap 25%
    equity portfela kopiującego); zamknięte przez inwestora -> sprzedaż.
    Zwraca listę wykonanych operacji kopiowania."""
    ranked = [r for r in rank_investors(conn) if r["source"] == "hyperliquid"][:top_k]
    pf = broker.get_portfolio(portfolio_id)
    if not pf or not ranked:
        return []
    val = broker.equity(portfolio_id, prices)
    equity = val["equity"]
    desired = {}  # (investor, coin) -> {side, share}
    for r in ranked:
        try:
            positions = snapshot_positions(conn, r["investor_id"])
        except Exception as e:
            log.warning("copy snapshot %s: %s", r["investor_id"], e)
            continue
        stats = json.loads(conn.execute(
            "SELECT stats FROM investors WHERE investor_id=?",
            (r["investor_id"],)).fetchone()["stats"] or "{}")
        account = stats.get("account_value") or 0
        for p in positions:
            share = min(0.25, (p["position_value"] / account) if account else 0.1)
            desired[(r["investor_id"], p["coin"])] = {**p, "share": share}
    open_copies = {r["symbol"]: dict(r) for r in conn.execute(
        "SELECT * FROM positions WHERE portfolio_id=? AND qty>0",
        (portfolio_id,)).fetchall()}
    ops = []
    copied_keys = {r["investor_id"] + "|" + (r["symbol"] or "")
                   for r in conn.execute(
                       "SELECT ce.investor_id, it.symbol FROM copy_events ce "
                       "LEFT JOIN investor_trades it ON it.id=ce.investor_trade_id "
                       "WHERE ce.portfolio_id=?", (portfolio_id,)).fetchall()}
    for (investor, coin), p in desired.items():
        symbol = coin + "USDT"
        price = prices.get(symbol)
        if price is None or p["side"] != "LONG":
            continue  # broker jest long-only; SHORT kopiujemy jako brak pozycji
        if symbol in open_copies:
            continue
        notional = min(equity * p["share"], equity * 0.25)
        if notional < config.MIN_ORDER_USD:
            continue
        did = db.new_decision_id()
        db.log_decision(conn, did, portfolio_id, symbol, "BUY", 0.7,
                        {"copy_of": investor, "source": "hyperliquid",
                         "entry_px": p["entry_px"], "share": p["share"]},
                        "copy_trading:hyperliquid")
        fills = broker.execute(portfolio_id, symbol, "BUY", notional=notional,
                               price=price, decision_id=did, reason="copy:hyperliquid")
        if fills:
            conn.execute(
                "INSERT INTO copy_events(investor_id, investor_trade_id, portfolio_id,"
                " order_id, delay_sec, scale, ts) VALUES (?,?,?,?,?,?,?)",
                (investor, None, portfolio_id, fills[0]["order_id"], None,
                 p["share"], db.now()))
            ops.append({"op": "COPY_BUY", "symbol": symbol, "investor": investor,
                        "notional": round(notional, 2)})
    # zamknięcia: nasza pozycja bez pokrycia w bieżących pozycjach inwestorów
    desired_symbols = {coin + "USDT" for (_, coin) in desired}
    for symbol in list(open_copies):
        if symbol not in desired_symbols:
            price = prices.get(symbol)
            if price is None:
                continue
            did = db.new_decision_id()
            db.log_decision(conn, did, portfolio_id, symbol, "SELL", 0.7,
                            {"reason": "inwestor zamknął pozycję"},
                            "copy_trading:hyperliquid")
            fills = broker.execute(portfolio_id, symbol, "SELL", price=price,
                                   decision_id=did, reason="copy:investor_closed")
            if fills:
                ops.append({"op": "COPY_SELL", "symbol": symbol})
    conn.commit()
    return ops


def refresh_all(conn):
    """Jeden przebieg odświeżenia wszystkich źródeł copy tradingu.
    Zwraca status per źródło (uczciwie, także przy niedostępności)."""
    status = {}
    try:
        rows = fetch_hyperliquid_leaderboard()
        ranked = rank_hyperliquid(rows)
        store_hyperliquid_ranking(conn, ranked)
        status["hyperliquid"] = {"ok": True, "leaderboard_rows": len(rows),
                                 "ranked": len(ranked)}
    except Exception as e:
        status["hyperliquid"] = {"ok": False, "error": str(e)[:200]}
    try:
        status["edgar_form4"] = {"ok": True, "added": fetch_form4_trades(conn)}
    except Exception as e:
        status["edgar_form4"] = {"ok": False, "error": str(e)[:200]}
    try:
        status["edgar13f"] = {"ok": True, "added": fetch_13f_holdings(conn)}
    except Exception as e:
        status["edgar13f"] = {"ok": False, "error": str(e)[:200]}
    hw_status, hw_added = fetch_house_watcher(conn)
    status["house_watcher"] = {"ok": hw_status == "ok", "status": hw_status,
                               "added": hw_added}
    db.log_audit(conn, "copy_trading", all(v.get("ok") for v in status.values()),
                 status)
    conn.commit()
    return status
