"""AKTYWNOŚĆ POLITYKÓW (Audyt v3, P10 — luka P2-GAP-1 z audytu v2).

Transakcje giełdowe członków Kongresu USA ujawniane na mocy STOCK Act.
To NIE są insiderzy SEC (Form 4) — tym zajmuje się copy_trading.py
(fetch_form4_trades). Politycy raportują transakcje własne/małżonków
w raportach PTR (Periodic Transaction Report), z opóźnieniem do ~45 dni.

ŹRÓDŁA — wyłącznie legalne, publiczne, bezpłatne (stan weryfikacji na żywo
2026-12-21, VM Muse):
1. House Stock Watcher (S3, dataset transakcji Izby Reprezentantów):
   https://house-stock-watcher-data.s3-us-west-2.amazonaws.com/data/all_transactions.json
   -> 2026-12-21: HTTP 403 (bucket niedostępny; potwierdzone też w prasie
   branżowej X/2026). Kod obsługuje jego schemat i źródło wróci do pracy,
   gdy bucket znów będzie publiczny.
2. Senate Stock Watcher (analogiczny dataset Senatu):
   https://senate-stock-watcher-data.s3-us-west-2.amazonaws.com/data/all_transactions.json
   -> 2026-12-21: również HTTP 403.
3. Congress Trading Monitor (GitHub, publiczny eksport budowany z OFICJALNYCH
   PTR House Clerk; każdy rekord ma doc_url do PDF w disclosures-clerk):
   https://raw.githubusercontent.com/kadoa-org/congress-trading-monitor/main/public/data/trades.json
   -> 2026-12-21: HTTP 200, schemat zweryfikowany (filer_name, chamber,
   ticker, transaction_type, amount_range_label, transaction_date,
   filing_date). To obecnie jedyne działające źródło transakcji.
4. Indeks PTR Izby (oficjalny, disclosures-clerk.house.gov/public_disc/
   financial-pdfs/{rok}FD.xml) -> HTTP 200; zawiera metadane zgłoszeń
   (FilingType='P', FilingDate, DocID), ale NIE same transakcje (te są
   w PDF-ach PTR). Używany wyłącznie jako diagnostyka dostępności, gdy
   źródła transakcji padną — nie zapisuje fikcyjnych transakcji.

POINT-IN-TIME (sedno modułu): każda transakcja ma disclosed_at = datę
PUBLIKACJI ujawnienia (disclosure_date / filing_date). Sygnały wolno
liczyć WYŁĄCZNIE z transakcji o disclosed_at <= as_of. Użycie
transaction_date jako czasu dostępności byłoby look-ahead bias:
transakcja z grudnia ujawniona w lutym nie istniała dla rynku w styczniu.
Filtr jest wymuszony w zapytaniu SQL aggregate_activity() i pokryty
testami (tests/test_auditv3_politicians.py).

OGRANICZENIA (uczciwie):
- Kwoty to PRZEDZIAŁY z PTR (np. "$1,001 - $15,000"), nie dokładne wartości.
- Daty mają granulację dzienną. Audyt v4 (zad. 7): sama data publikacji
  BEZ godziny nie pozwala zakładać dostępności od północy UTC dnia
  publikacji — ujawnienie mogło zostać opublikowane o dowolnej porze tego
  dnia. Dla rekordów tylko z datą disclosed_at = NASTĘPNY dzień 00:00 UTC
  (bardziej konserwatywne niż koniec dnia publikacji 23:59:59 UTC — o tę
  jedną sekundę później, a przy tym prosta, całkowitodzienna granica).
  Rekordy z pełnym timestampem zachowują swój dokładny czas.
- Tickery to akcje USA (np. AAPL) — NIE symbole systemu (BTCUSDT itd.).
  NIE ma mapowania ticker->krypto i moduł go nie wymyśla: portfele krypto
  mogą używać agregatu wyłącznie jako kontekstu makro albo wcale.
- Błąd źródła = brak aktualizacji i jawny status; stare dane NIGDY nie
  są kasowane. Zero generowanych danych.
"""
import calendar
import os
import time
import xml.etree.ElementTree as ET

import requests

import config
import db

_session = requests.Session()
_session.headers.update(config.HTTP_HEADERS)

HOUSE_WATCHER_URL = ("https://house-stock-watcher-data.s3-us-west-2."
                     "amazonaws.com/data/all_transactions.json")
SENATE_WATCHER_URL = ("https://senate-stock-watcher-data.s3-us-west-2."
                      "amazonaws.com/data/all_transactions.json")
MIRROR_URL = ("https://raw.githubusercontent.com/kadoa-org/"
              "congress-trading-monitor/main/public/data/trades.json")
HOUSE_CLERK_INDEX = ("https://disclosures-clerk.house.gov/public_disc/"
                     "financial-pdfs/{year}FD.xml")

# (nazwa źródła, URL, wymuszona izba albo None = z rekordu)
TRANSACTION_SOURCES = [
    ("house_stock_watcher", HOUSE_WATCHER_URL, "house"),
    ("senate_stock_watcher", SENATE_WATCHER_URL, "senate"),
    ("congress_trading_monitor", MIRROR_URL, None),
]

ENABLED = os.environ.get("QUANT_POLITICIANS_ENABLED", "1") != "0"


# ------------------------------------------------------------------ daty
def _parse_date(value):
    """Data -> epoch (północ UTC). Akceptuje epoch, 'YYYY-MM-DD',
    'MM/DD/YYYY' i ISO datetime. None, gdy nie da się sparsować."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return calendar.timegm(time.strptime(s[:19], fmt))
        except (ValueError, OverflowError):
            continue
    return None


import re as _re

_DATE_ONLY_RE = _re.compile(r"^\d{4}-\d{2}-\d{2}$|^\d{2}/\d{2}/\d{4}$")


def _is_date_only(value):
    """True, gdy wartość to sama data bez składowej godzinowej."""
    return isinstance(value, str) and bool(_DATE_ONLY_RE.match(value.strip()))


def _parse_disclosed_at(value):
    """Czas DOSTĘPNOŚCI ujawnienia (audyt v4, zad. 7).

    Rekord tylko z datą: publikacja mogła nastąpić o dowolnej porze dnia,
    więc konserwatywnie dostępność dopiero od następnego dnia 00:00 UTC
    (północ dnia publikacji + 86400 s; późniejsze — a więc bardziej
    konserwatywne — niż koniec dnia publikacji 23:59:59 UTC).
    Pełny timestamp / epoch: zachowany bez zmian."""
    ts = _parse_date(value)
    if ts is None:
        return None
    if _is_date_only(value):
        return ts + 86400
    return ts


def _norm_type(raw):
    t = str(raw or "").strip().lower()
    if "purchase" in t or t in ("buy", "b"):
        return "buy"
    if "sale" in t or "sell" in t or t in ("s",):
        return "sell"
    if "exchange" in t:
        return "exchange"
    return "other"


def normalize_record(rec, source, chamber=None):
    """Rekord źródłowy (schemat House/Senate Stock Watcher ALBO mirror
    Congress Trading Monitor) -> wiersz politician_trades albo None,
    gdy rekord nie ma tickera / polityka / kompletu dat."""
    politician = (rec.get("representative") or rec.get("senator")
                  or rec.get("filer_name") or "").strip()
    ticker = str(rec.get("ticker") or "").strip().upper()
    if not politician or not ticker or ticker in ("--", "N/A", "NA", "NONE"):
        return None
    tx_date = _parse_date(rec.get("transaction_date"))
    disclosed = _parse_disclosed_at(rec.get("disclosure_date")
                                    or rec.get("filing_date")
                                    or rec.get("date_recieved"))
    if tx_date is None or disclosed is None:
        return None
    ch = chamber or str(rec.get("chamber") or "").strip().lower() \
        or ("senate" if rec.get("senator") else "house")
    return {
        "politician": politician,
        "chamber": ch,
        "ticker": ticker,
        "type": _norm_type(rec.get("type") or rec.get("transaction_type")),
        "amount_range": str(rec.get("amount") or rec.get("amount_range_label")
                            or "").strip() or None,
        "transaction_date": tx_date,
        "disclosed_at": disclosed,
        "source": source,
    }


# ------------------------------------------------------------------ pobieranie
def _fetch_json(url):
    r = _session.get(url, timeout=config.REQUEST_TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise ValueError("odpowiedź źródła nie jest listą JSON")
    return data


def fetch_house_clerk_ptr_index(year=None):
    """Oficjalny indeks zgłoszeń Izby: lista zgłoszeń PTR (FilingType='P')
    z datą publikacji. TYLKO metadane zgłoszeń — bez transakcji."""
    year = year or time.gmtime().tm_year
    r = _session.get(HOUSE_CLERK_INDEX.format(year=year),
                     timeout=config.REQUEST_TIMEOUT)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    for m in root.iter("Member"):
        if (m.findtext("FilingType") or "").strip() != "P":
            continue
        name = " ".join(x for x in ((m.findtext("First") or "").strip(),
                                    (m.findtext("Last") or "").strip()) if x)
        out.append({"politician": name,
                    "filing_date": _parse_date(m.findtext("FilingDate")),
                    "doc_id": (m.findtext("DocID") or "").strip(),
                    "year": year})
    return out


def store_trades(conn, rows):
    """Zapis idempotentny: UNIQUE na kluczu naturalnym + INSERT OR IGNORE."""
    n = 0
    fetched = db.now()
    for row in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO politician_trades(politician, chamber,"
            " ticker, type, amount_range, transaction_date, disclosed_at,"
            " source, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (row["politician"], row["chamber"], row["ticker"], row["type"],
             row["amount_range"], row["transaction_date"], row["disclosed_at"],
             row["source"], fetched))
        n += cur.rowcount
    conn.commit()
    return n


def fetch_and_store(conn):
    """Próbuje każde źródło transakcji po kolei; zapisuje to, co odpowie.
    Błąd źródła NIE kasuje starych danych i jest jawny w statusie.
    Zwraca dict: ok (czy cokolwiek się udało), stored_new, per-źródło status."""
    statuses = {}
    stored_new = 0
    fetched_records = 0
    any_ok = False
    for name, url, chamber in TRANSACTION_SOURCES:
        try:
            raw = _fetch_json(url)
        except Exception as e:
            statuses[name] = {"status": "error", "detail": str(e)[:200]}
            continue
        rows = [r for r in (normalize_record(x, name, chamber) for x in raw)
                if r is not None]
        stored_new += store_trades(conn, rows)
        fetched_records += len(rows)
        any_ok = True
        statuses[name] = {"status": "ok", "records": len(rows)}
    out = {"ok": any_ok, "stored_new": stored_new,
           "records": fetched_records, "sources": statuses}
    if not any_ok:
        # Diagnostyka ostatniej szansy: czy oficjalny indeks PTR żyje?
        try:
            ptr = fetch_house_clerk_ptr_index()
            out["house_clerk_ptr_index"] = {"status": "ok",
                                            "ptr_filings": len(ptr)}
        except Exception as e:
            out["house_clerk_ptr_index"] = {"status": "error",
                                            "detail": str(e)[:200]}
    db.log_audit(conn, "politicians_refresh", any_ok,
                 {k: v.get("status") for k, v in statuses.items()})
    conn.commit()
    return out


# ------------------------------------------------------------------ sygnał
def aggregate_activity(conn, as_of=None, days=90):
    """Agregacja netto kupna/sprzedaży per ticker za ostatnie `days` dni
    WEDŁUG disclosed_at, licząc WYŁĄCZNIE transakcje ujawnione do `as_of`
    (point-in-time). Zwraca {ticker: {buys, sells, exchanges, net,
    transactions, direction}}; pusty dict, gdy brak danych."""
    as_of = int(as_of) if as_of is not None else db.now()
    since = as_of - int(days) * 86400
    rows = conn.execute(
        "SELECT ticker, type, COUNT(*) n FROM politician_trades "
        "WHERE disclosed_at<=? AND disclosed_at>=? GROUP BY ticker, type",
        (as_of, since)).fetchall()
    out = {}
    for r in rows:
        e = out.setdefault(r["ticker"], {"buys": 0, "sells": 0, "exchanges": 0,
                                         "net": 0, "transactions": 0})
        if r["type"] == "buy":
            e["buys"] += r["n"]
        elif r["type"] == "sell":
            e["sells"] += r["n"]
        elif r["type"] == "exchange":
            e["exchanges"] += r["n"]
        e["transactions"] += r["n"]
    for e in out.values():
        e["net"] = e["buys"] - e["sells"]
        e["direction"] = ("BUY" if e["net"] > 0 else
                          "SELL" if e["net"] < 0 else "HOLD")
    return out


def signal_for_ticker(conn, ticker, as_of=None, days=90):
    """Sygnał kontekstowy dla jednego tickera AKCJI (nie symbolu krypto).
    None, gdy brak ujawnionych transakcji w oknie — nigdy nie wymyśla."""
    as_of = int(as_of) if as_of is not None else db.now()
    agg = aggregate_activity(conn, as_of=as_of, days=days)
    e = agg.get(str(ticker).upper())
    if e is None:
        return None
    return {"source": "politician_trades", "ticker": str(ticker).upper(),
            "as_of": as_of, "window_days": days, **e}
