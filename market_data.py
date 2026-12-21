"""Współdzielony Market Data Engine.

Zasada z rozdz. 23: jedno pobranie na instrument/interwał — cache w SQLite,
fan-out do wszystkich strategii. NIGDY 100 osobnych pobrań tych samych danych.
Źródła: Binance public REST, Yahoo Finance chart API, CoinGecko free.
Diagnostyka (rozdz. 35): przełączanie źródła krypto Binance <-> CoinGecko.
"""
import json
import logging
import time

import pandas as pd
import requests

import config
import data_quality
import db

log = logging.getLogger("quant.market_data")

_session = requests.Session()
_session.headers.update(config.HTTP_HEADERS)
_stats = {"fetches": 0, "cache_hits": 0, "errors": []}


def stats():
    return dict(_stats)


def _get(url, params=None, timeout=config.REQUEST_TIMEOUT):
    _stats["fetches"] += 1
    r = _session.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r


# ---------------------------------------------------------------- świece krypto
def fetch_binance_klines(symbol, interval=config.CANDLE_INTERVAL, limit=config.CANDLE_LIMIT):
    r = _get(f"{config.BINANCE_BASE}/api/v3/klines",
             {"symbol": symbol, "interval": interval, "limit": limit})
    rows = r.json()
    return pd.DataFrame([{
        "open_time": int(k[0]) // 1000, "open": float(k[1]), "high": float(k[2]),
        "low": float(k[3]), "close": float(k[4]), "volume": float(k[5]),
    } for k in rows])


def fetch_coingecko_klines(symbol, days=21):
    """Awaryjne źródło krypto (rozdz. 35): CoinGecko OHLC (granularność zależna od zakresu)."""
    coin = {"BTCUSDT": "bitcoin", "ETHUSDT": "ethereum", "SOLUSDT": "solana",
            "XRPUSDT": "ripple", "DOGEUSDT": "dogecoin", "ADAUSDT": "cardano",
            "LINKUSDT": "chainlink", "AVAXUSDT": "avalanche-2"}[symbol]
    r = _get(f"{config.COINGECKO_BASE}/api/v3/coins/{coin}/ohlc",
             {"vs_currency": "usd", "days": days})
    rows = r.json()
    return pd.DataFrame([{
        "open_time": int(k[0]) // 1000, "open": float(k[1]), "high": float(k[2]),
        "low": float(k[3]), "close": float(k[4]), "volume": 0.0,
    } for k in rows])


def store_candles(conn, symbol, interval, df):
    if df is None or df.empty:
        return 0
    n = 0
    for _, row in df.iterrows():
        cur = conn.execute(
            "INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?)",
            (symbol, interval, int(row["open_time"]), float(row["open"]),
             float(row["high"]), float(row["low"]), float(row["close"]),
             float(row["volume"])))
        n += cur.rowcount
    conn.commit()
    return n


def load_candles(conn, symbol, interval=config.CANDLE_INTERVAL, limit=config.CANDLE_LIMIT):
    rows = conn.execute(
        "SELECT open_time, open, high, low, close, volume FROM candles "
        "WHERE symbol=? AND interval=? ORDER BY open_time DESC LIMIT ?",
        (symbol, interval, limit)).fetchall()
    if not rows:
        return pd.DataFrame(columns=["open_time", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame([dict(r) for r in rows]).sort_values("open_time").reset_index(drop=True)
    _stats["cache_hits"] += 1
    return df


MAX_FETCH_WORKERS = 8  # Audyt v3 (P10): limit równoległości pobrań sieciowych


def _fetch_crypto_one(args):
    """Pobranie świec JEDNEGO symbolu (bez zapisu do bazy — zapis robi
    wątek główny sekwencyjnie). Zwraca (symbol, df|None, source|None)."""
    sym, interval = args
    try:
        return sym, fetch_binance_klines(sym, interval), "binance"
    except Exception as e:  # przełączenie źródła (rozdz. 35)
        _stats["errors"].append(f"{sym}: binance {e}")
        try:
            return sym, fetch_coingecko_klines(sym), "coingecko-fallback"
        except Exception as e2:
            _stats["errors"].append(f"{sym}: coingecko {e2}")
            return sym, None, None


def refresh_crypto(conn, symbols=None, interval=config.CANDLE_INTERVAL):
    """Jedno pobranie per symbol; wynik trafia do cache i jest współdzielony.

    Audyt v3 (P10, rekomendacja PERFORMANCE_REPORT nr 1): pobieranie
    sieciowe RÓWNOLEGŁE per symbol (ThreadPoolExecutor, <=8 wątków);
    executor.map zachowuje kolejność symboli wejściowych, a zapis do
    SQLite odbywa się sekwencyjnie w wątku głównym w tej samej kolejności
    co wersja sekwencyjna. Błąd jednego symbolu nie wywraca reszty —
    jak dotąd: fallback do cache."""
    from concurrent.futures import ThreadPoolExecutor
    symbols = list(symbols or config.CRYPTO_SYMBOLS)
    with ThreadPoolExecutor(max_workers=MAX_FETCH_WORKERS) as ex:
        fetched = list(ex.map(_fetch_crypto_one,
                              [(s, interval) for s in symbols]))
    out = {}
    for sym, df, src in fetched:
        if df is None:
            out[sym] = load_candles(conn, sym, interval)
            continue
        store_candles(conn, sym, interval, df)
        out[sym] = df
        out[sym].attrs["source"] = src
    return out


# ---------------------------------------------------------------- ceny / książka
def fetch_ticker_price(symbol):
    r = _get(f"{config.BINANCE_BASE}/api/v3/ticker/price", {"symbol": symbol})
    return float(r.json()["price"])


def fetch_depth(symbol, limit=20):
    r = _get(f"{config.BINANCE_BASE}/api/v3/depth", {"symbol": symbol, "limit": limit})
    d = r.json()
    bids = sum(float(p) * float(q) for p, q in d["bids"])
    asks = sum(float(p) * float(q) for p, q in d["asks"])
    best_bid = float(d["bids"][0][0]) if d["bids"] else 0.0
    best_ask = float(d["asks"][0][0]) if d["asks"] else 0.0
    spread_pct = ((best_ask - best_bid) / best_bid * 100) if best_bid else 0.0
    return {"bid_value": bids, "ask_value": asks, "best_bid": best_bid,
            "best_ask": best_ask, "spread_pct": spread_pct,
            "imbalance": (bids - asks) / (bids + asks) if (bids + asks) else 0.0}


def fetch_funding_oi(symbol):
    """Funding rate + open interest z Binance Futures (publiczne, bez klucza)."""
    out = {"funding_rate": None, "open_interest": None}
    try:
        r = _get(f"{config.BINANCE_FAPI}/fapi/v1/premiumIndex", {"symbol": symbol})
        out["funding_rate"] = float(r.json()["lastFundingRate"])
    except Exception as e:
        _stats["errors"].append(f"funding {symbol}: {e}")
    try:
        r = _get(f"{config.BINANCE_FAPI}/fapi/v1/openInterest", {"symbol": symbol})
        out["open_interest"] = float(r.json()["openInterest"])
    except Exception as e:
        _stats["errors"].append(f"oi {symbol}: {e}")
    return out


def fetch_exchange_info_symbols():
    """Lista notowanych par — do wykrywania nowych listingów (rozdz. 27)."""
    r = _get(f"{config.BINANCE_BASE}/api/v3/exchangeInfo")
    return {s["symbol"] for s in r.json()["symbols"] if s["status"] == "TRADING"}


# ---------------------------------------------------------------- makro (Yahoo)
def fetch_yahoo(ticker, range_="6mo", interval="1d"):
    r = _get(f"{config.YAHOO_BASE}/v8/finance/chart/{ticker}",
             {"range": range_, "interval": interval})
    res = r.json()["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({
        "open_time": [int(t) for t in ts], "open": q["open"], "high": q["high"],
        "low": q["low"], "close": q["close"],
        "volume": q.get("volume", [0] * len(ts)),
    }).dropna(subset=["close"]).reset_index(drop=True)
    return df


def _fetch_macro_one(ticker):
    try:
        return ticker, fetch_yahoo(ticker)
    except Exception as e:
        _stats["errors"].append(f"yahoo {ticker}: {e}")
        return ticker, None


def refresh_macro(conn):
    """Jak refresh_crypto: pobieranie równoległe (Audyt v3 P10),
    zapis sekwencyjny, kolejność tickerów zachowana."""
    from concurrent.futures import ThreadPoolExecutor
    tickers = list(config.MACRO_TICKERS)
    with ThreadPoolExecutor(max_workers=MAX_FETCH_WORKERS) as ex:
        fetched = list(ex.map(_fetch_macro_one, tickers))
    out = {}
    for ticker, df in fetched:
        if df is None:
            out[ticker] = load_candles(conn, ticker, "1d")
        else:
            store_candles(conn, ticker, "1d", df)
            out[ticker] = df
    return out


# ---------------------------------------------------------------- CoinGecko
def fetch_stablecoin_share():
    """Udział stablecoinów w kapitalizacji rynku (rozdz. 29) — CoinGecko free."""
    try:
        g = _get(f"{config.COINGECKO_BASE}/api/v3/global").json()["data"]
        total = g["total_market_cap"]["usd"]
        out = {"total_market_cap": total, "btc_dominance": g["market_cap_percentage"].get("btc")}
        share = 0.0
        for cid in ("tether", "usd-coin"):
            d = _get(f"{config.COINGECKO_BASE}/api/v3/coins/{cid}",
                     {"localization": "false", "tickers": "false", "market_data": "true",
                      "community_data": "false", "developer_data": "false"})
            mc = d.json()["market_data"]["market_cap"]["usd"]
            out[cid] = mc
            share += mc
        out["stablecoin_share_pct"] = share / total * 100 if total else None
        return out
    except Exception as e:
        _stats["errors"].append(f"coingecko global: {e}")
        return None


def latest_prices_with_quality(conn, symbols=None, now=None):
    """Jak latest_prices, ale zwraca też status jakości per symbol:
    (prices, {symbol: QualityStatus}). Świeca starsza niż TTL
    (data_quality.candle_ttl_sec dla interwału cache), z przyszłości,
    z ceną <= 0 / NaN albo ujemnym wolumenem jest POMIJANA w prices
    i logowana z powodem — nieświeża cena nigdy nie udaje bieżącej."""
    symbols = symbols or config.CRYPTO_SYMBOLS
    now = int(time.time()) if now is None else now
    ttl = data_quality.candle_ttl_sec(config.CANDLE_INTERVAL)
    prices, quality = {}, {}
    for sym in symbols:
        df = load_candles(conn, sym)
        if df.empty:
            quality[sym] = data_quality.QualityStatus(
                False, "no_candles", symbol=sym, source="candles_cache")
            continue
        last = df.iloc[-1]
        st = data_quality.validate_price(
            sym, float(last["close"]), int(last["open_time"]),
            source="candles_cache", now=now, ttl_sec=ttl,
            volume=float(last["volume"]) if "volume" in last else None)
        quality[sym] = st
        if st.ok:
            prices[sym] = float(last["close"])
        else:
            log.warning("latest_prices: pomijam %s — %s (ts=%s, wiek=%s)",
                        sym, st.reason, st.ts, st.age_sec)
    return prices, quality


def latest_prices(conn, symbols=None):
    prices, _quality = latest_prices_with_quality(conn, symbols)
    return prices
