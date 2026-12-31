"""Współdzielony Market Data Engine.

Zasada z rozdz. 23: jedno pobranie na instrument/interwał — cache w SQLite,
fan-out do wszystkich strategii. NIGDY 100 osobnych pobrań tych samych danych.
Źródła: Binance public REST, Yahoo Finance chart API, CoinGecko free.
Diagnostyka (rozdz. 35): przełączanie źródła krypto Binance <-> CoinGecko.
"""
import json
import time

import pandas as pd
import requests

import config
import db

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
        # pole 9 klines Binance: taker buy base asset volume (order flow, lab_sosnoff)
        "taker_buy_volume": float(k[9]) if len(k) > 9 and k[9] is not None else None,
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
        # taker_buy_volume: obecne tylko dla świec z Binance (klines pole 9);
        # CoinGecko/Yahoo zostawiają NULL (kompatybilność wsteczna).
        tbv = row["taker_buy_volume"] if "taker_buy_volume" in row else None
        if tbv is not None and pd.isna(tbv):
            tbv = None
        cur = conn.execute(
            "INSERT OR REPLACE INTO candles "
            "(symbol, interval, open_time, open, high, low, close, volume, taker_buy_volume) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (symbol, interval, int(row["open_time"]), float(row["open"]),
             float(row["high"]), float(row["low"]), float(row["close"]),
             float(row["volume"]), None if tbv is None else float(tbv)))
        n += cur.rowcount
    conn.commit()
    return n


def load_candles(conn, symbol, interval=config.CANDLE_INTERVAL, limit=config.CANDLE_LIMIT):
    rows = conn.execute(
        "SELECT open_time, open, high, low, close, volume, taker_buy_volume FROM candles "
        "WHERE symbol=? AND interval=? ORDER BY open_time DESC LIMIT ?",
        (symbol, interval, limit)).fetchall()
    if not rows:
        return pd.DataFrame(columns=["open_time", "open", "high", "low", "close",
                                     "volume", "taker_buy_volume"])
    df = pd.DataFrame([dict(r) for r in rows]).sort_values("open_time").reset_index(drop=True)
    _stats["cache_hits"] += 1
    return df


def refresh_crypto(conn, symbols=None, interval=config.CANDLE_INTERVAL):
    """Jedno pobranie per symbol; wynik trafia do cache i jest współdzielony."""
    symbols = symbols or config.CRYPTO_SYMBOLS
    out = {}
    for sym in symbols:
        try:
            df = fetch_binance_klines(sym, interval)
            src = "binance"
        except Exception as e:  # przełączenie źródła (rozdz. 35)
            _stats["errors"].append(f"{sym}: binance {e}")
            try:
                df = fetch_coingecko_klines(sym)
                src = "coingecko-fallback"
            except Exception as e2:
                _stats["errors"].append(f"{sym}: coingecko {e2}")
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


def refresh_macro(conn):
    out = {}
    for ticker in config.MACRO_TICKERS:
        try:
            df = fetch_yahoo(ticker)
            store_candles(conn, ticker, "1d", df)
            out[ticker] = df
        except Exception as e:
            _stats["errors"].append(f"yahoo {ticker}: {e}")
            out[ticker] = load_candles(conn, ticker, "1d")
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


def latest_prices(conn, symbols=None):
    symbols = symbols or config.CRYPTO_SYMBOLS
    prices = {}
    for sym in symbols:
        df = load_candles(conn, sym)
        if not df.empty:
            prices[sym] = float(df["close"].iloc[-1])
    return prices


# ------------------------------------------------- świeżość i zgodność cen
# Poprawka 2026-12-29 (pkt 4 audytu): nie ufamy cenom bez weryfikacji.
# Cena jest użyteczna do handlu TYLKO gdy: (1) znamy jej timestamp i jest
# świeża (config.PRICE_MAX_AGE_SEC), (2) dla BTC/ETH zgadza się z niezależnym
# feedem CoinGecko w granicach config.PRICE_CROSS_FEED_MAX_DEV_PCT.
# Brak weryfikacji (brak świecy, błąd feeda) = NIEPOPRAWNA (fail-closed).
_COINGECKO_IDS = {"BTCUSDT": "bitcoin", "ETHUSDT": "ethereum", "SOLUSDT": "solana",
                  "XRPUSDT": "ripple", "DOGEUSDT": "dogecoin", "ADAUSDT": "cardano",
                  "LINKUSDT": "chainlink", "AVAXUSDT": "avalanche-2"}


def fetch_coingecko_price(symbol):
    """Aktualna cena z niezależnego feeda (CoinGecko /simple/price)."""
    coin = _COINGECKO_IDS[symbol]
    r = _get(f"{config.COINGECKO_BASE}/api/v3/simple/price",
             {"ids": coin, "vs_currencies": "usd"})
    return float(r.json()[coin]["usd"])


def validate_prices(conn, now=None, cross_check=fetch_coingecko_price):
    """Weryfikuje ceny z cache świec. Zwraca {symbol: {ok, price, last_open_time,
    age_sec, cross_price, cross_dev_pct, problems[]}}.
    cross_check jest wstrzykiwalny (testy nie robią sieci)."""
    now = int(time.time()) if now is None else now
    out = {}
    for sym in config.CRYPTO_SYMBOLS:
        df = load_candles(conn, sym)
        problems = []
        price = None
        last_open = None
        age = None
        if df is None or df.empty:
            problems.append("brak świec w cache")
        else:
            last_open = int(df["open_time"].iloc[-1])
            price = float(df["close"].iloc[-1])
            age = now - last_open
            if age > config.PRICE_MAX_AGE_SEC:
                problems.append(
                    f"cena nieaktualna: wiek {age}s > próg {config.PRICE_MAX_AGE_SEC}s")
            if price <= 0:
                problems.append("cena <= 0")
        cross_price = None
        cross_dev = None
        if sym in config.PRICE_CROSS_FEED_SYMBOLS and price:
            try:
                cross_price = cross_check(sym)
                cross_dev = abs(price - cross_price) / cross_price * 100.0
                if cross_dev > config.PRICE_CROSS_FEED_MAX_DEV_PCT:
                    problems.append(
                        f"rozjazd z CoinGecko: {cross_dev:.2f}% > "
                        f"{config.PRICE_CROSS_FEED_MAX_DEV_PCT}%")
            except Exception as e:
                problems.append(f"brak weryfikacji CoinGecko: {e}")
        out[sym] = {"ok": not problems, "price": price,
                    "last_open_time": last_open, "age_sec": age,
                    "cross_price": cross_price, "cross_dev_pct": cross_dev,
                    "problems": problems}
    return out
