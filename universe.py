"""ROZBUDOWA DANYCH (Etap 9 audytu).

- Universe krypto: min. 100 najbardziej płynnych par USDT z Binance
  (ranking wolumenu 24h z /ticker/24hr, status TRADING z exchangeInfo,
  wykluczone pary stablecoin/stablecoin i tokeny lewarowane).
- Akcje/ETF/indeksy USA z Yahoo: koszyk ETF + pozycje portfela Karola
  + indeksy i makro (w tym ^TNX).
- Historia: paginacja świec Binance (endTime) — więcej niż jeden limit 1000.
- Jakość danych: wykrywanie luk, duplikatów i błędnych notowań (spike)
  z raportem do tabeli data_quality. ŻADNYCH sztucznych danych: braki
  są raportowane, nie wypełniane.
"""
import json
import time

import pandas as pd
import requests

import config
import db
import market_data

_session = requests.Session()
_session.headers.update(config.HTTP_HEADERS)

UNIVERSE_MIN = 100
EXCLUDED_BASES = {"USDC", "FDUSD", "TUSD", "DAI", "BUSD", "EUR", "GBP",
                  "BRL", "TRY", "UAH", "PLN", "USD1", "BFUSD", "XUSD"}
LEVERAGED_SUFFIXES = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")

EQUITY_TICKERS = ["SPY", "QQQ", "DIA", "IWM", "VTI",
                  # pozycje portfela Karola (22) — zweryfikowane tickery
                  "PSX", "MU", "OKTA", "AAPL", "PANW", "JPM", "LLY", "EW",
                  "BA", "BE", "CAT", "AVAV", "MP", "V", "SMCI", "CHTR",
                  "WDC", "AMAT", "SNDK", "AVGO", "XYZ"]
EXTRA_MACRO = {"^TNX": "US 10Y Yield"}

INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800,
                    "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}
BINANCE_INTERVALS = list(INTERVAL_SECONDS)


# ------------------------------------------------------------------ universe krypto
def fetch_top_usdt_pairs(min_n=UNIVERSE_MIN):
    """Top pary USDT wg wolumenu 24h (Binance, publiczne). Zwraca listę
    symboli (może być < min_n tylko, gdy giełda ma mniej płynnych par)."""
    info = _session.get(f"{config.BINANCE_BASE}/api/v3/exchangeInfo",
                        timeout=config.REQUEST_TIMEOUT)
    info.raise_for_status()
    trading = {s["symbol"]: s["baseAsset"] for s in info.json()["symbols"]
               if s["status"] == "TRADING" and s["symbol"].endswith("USDT")}
    tick = _session.get(f"{config.BINANCE_BASE}/api/v3/ticker/24hr",
                        timeout=config.REQUEST_TIMEOUT)
    tick.raise_for_status()
    rows = []
    for t in tick.json():
        sym = t["symbol"]
        if sym not in trading or sym.endswith(LEVERAGED_SUFFIXES):
            continue
        if trading[sym] in EXCLUDED_BASES:
            continue
        rows.append((sym, float(t["quoteVolume"])))
    rows.sort(key=lambda x: -x[1])
    return [s for s, _ in rows[:max(min_n, UNIVERSE_MIN)]]


def store_universe(conn, symbols):
    conn.execute("INSERT OR REPLACE INTO risk_state VALUES (?,?,?)",
                 ("universe:crypto", json.dumps(symbols), db.now()))
    conn.commit()


def load_universe(conn):
    row = conn.execute("SELECT value FROM risk_state WHERE key='universe:crypto'").fetchone()
    if row:
        try:
            return json.loads(row["value"])
        except Exception:
            pass
    return list(config.CRYPTO_SYMBOLS)


# ------------------------------------------------------------------ historia z paginacją
def fetch_klines_paginated(symbol, interval="1h", total=2000):
    """Pobiera do `total` świec wstecz, stronicując endTime (limit API 1000)."""
    out = []
    end_time = None
    remaining = total
    while remaining > 0:
        limit = min(1000, remaining)
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if end_time is not None:
            params["endTime"] = end_time
        r = _session.get(f"{config.BINANCE_BASE}/api/v3/klines", params=params,
                         timeout=config.REQUEST_TIMEOUT)
        r.raise_for_status()
        rows = r.json()
        if not rows:
            break
        out.extend(rows)
        end_time = int(rows[0][0]) - 1
        remaining -= len(rows)
        if len(rows) < limit:
            break
        time.sleep(0.05)
    df = pd.DataFrame([{
        "open_time": int(k[0]) // 1000, "open": float(k[1]), "high": float(k[2]),
        "low": float(k[3]), "close": float(k[4]), "volume": float(k[5]),
        # pole 9 klines: taker buy volume — spójnie z market_data.fetch_binance_klines,
        # inaczej refresh universum nadpisywałby kolumnę wartościami NULL
        "taker_buy_volume": float(k[9]) if len(k) > 9 and k[9] is not None else None,
    } for k in out])
    return df.drop_duplicates(subset=["open_time"]).sort_values("open_time").reset_index(drop=True)


def refresh_universe(conn, top_n=UNIVERSE_MIN, intervals=("1h",), history=500):
    """Odświeża universe i świece top par. Zwraca raport (uczciwy)."""
    try:
        symbols = fetch_top_usdt_pairs(top_n)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    store_universe(conn, symbols)
    stored = {}
    errors = 0
    for sym in symbols:
        for interval in intervals:
            try:
                df = fetch_klines_paginated(sym, interval, total=history)
                stored[sym] = stored.get(sym, 0) + market_data.store_candles(
                    conn, sym, interval, df)
            except Exception:
                errors += 1
    db.log_audit(conn, "universe_refresh", errors == 0,
                 {"symbols": len(symbols), "errors": errors})
    return {"ok": errors == 0, "symbols": len(symbols),
            "candles_stored": int(sum(stored.values())), "errors": errors}


def refresh_equities(conn):
    """Świece dzienne akcji/ETF/indeksów/makro z Yahoo do wspólnego cache."""
    out = {}
    tickers = EQUITY_TICKERS + list(config.MACRO_TICKERS) + list(EXTRA_MACRO)
    for t in tickers:
        try:
            df = market_data.fetch_yahoo(t, range_="2y", interval="1d")
            market_data.store_candles(conn, t, "1d", df)
            out[t] = len(df)
        except Exception as e:
            out[t] = f"error: {str(e)[:80]}"
    db.log_audit(conn, "equities_refresh", True,
                 {"ok": sum(1 for v in out.values() if isinstance(v, int)),
                  "total": len(tickers)})
    return out


# ------------------------------------------------------------------ jakość danych
def check_frame_quality(df, interval="1h", spike_threshold=0.25):
    """Analiza ramki świec: luki czasowe, duplikaty, spike'i cenowe.
    Zwraca dict z licznikami — dane NIE są modyfikowane."""
    if df is None or df.empty:
        return {"rows": 0, "gaps": 0, "duplicates": 0, "spikes": 0}
    step = INTERVAL_SECONDS.get(interval, 3600)
    ts = df["open_time"].astype(int)
    diffs = ts.diff().dropna()
    gaps = int(sum(max(0, int(d // step) - 1) for d in diffs if d > step))
    duplicates = int(ts.duplicated().sum())
    body = (df["close"] / df["open"] - 1).abs()
    spikes = int((body > spike_threshold).sum())
    return {"rows": int(len(df)), "gaps": gaps, "duplicates": duplicates,
            "spikes": spikes}


def quality_check(conn, symbol, interval="1h", spike_threshold=0.25):
    """Kontrola jakości świec z cache + zapis raportu do data_quality."""
    df = market_data.load_candles(conn, symbol, interval, limit=100000)
    q = check_frame_quality(df, interval, spike_threshold)
    last_ts = int(df["open_time"].iloc[-1]) if len(df) else None
    conn.execute(
        "INSERT INTO data_quality(symbol, interval, gaps, duplicates, spikes,"
        " last_ts, detail, ts) VALUES (?,?,?,?,?,?,?,?)",
        (symbol, interval, q["gaps"], q["duplicates"], q["spikes"], last_ts,
         json.dumps(q), db.now()))
    conn.commit()
    return q


def quality_report(conn, symbols=None, interval="1h"):
    """Raport jakości dla listy symboli (domyślnie universe z bazy)."""
    symbols = symbols or load_universe(conn)
    out = {}
    for sym in symbols:
        out[sym] = quality_check(conn, sym, interval)
    bad = {s: q for s, q in out.items()
           if q["gaps"] or q["duplicates"] or q["spikes"]}
    return {"checked": len(out), "with_issues": len(bad), "issues": bad}
