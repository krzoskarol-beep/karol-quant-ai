"""BACKFILL HISTORII ML (Audyt v4, zad. 8).

Pobiera godzinowe świece (1h) dla config.CRYPTO_SYMBOLS z publicznego
Binance REST (config.BINANCE_BASE = data-api.binance.vision — publiczny
mirror danych rynkowych; api.binance.com zwraca z tej sieci HTTP 451,
co skrypt zgłasza jawnie, gdy mirror też padnie) i zapisuje je do
data/history/<SYMBOL>_1h.csv (data/ jest w .gitignore — dużych danych
NIE commitujemy; commitowany jest kod i dokumentacja zakresów
w ML_VALIDATION.md).

Zasady:
- paginacja startTime, limit=1000 świec na żądanie (maks. API),
- wznawialność: istniejący plik -> pobieranie od ostatniej świecy + 1h,
- dedup po open_time, sortowanie rosnące, zapis atomowy (tmp + rename),
- brak danych / błąd sieci = jawny status per symbol, zero fikcyjnych
  świec; zakres faktycznie pobrany zwraca main() i wypisuje wprost.

Użycie:
  python backfill_history.py [--years 3] [--symbols BTCUSDT,ETHUSDT]
                             [--end <epoch>] [--out data/history]
"""
import argparse
import os
import sys
import time

import pandas as pd
import requests

import config

COLUMNS = ["open_time", "open", "high", "low", "close", "volume"]
PAGE = 1000
_session = requests.Session()
_session.headers.update(config.HTTP_HEADERS)


def parse_klines(rows):
    """Surowe wiersze klines Binance -> DataFrame w schemacie systemu."""
    return pd.DataFrame([{
        "open_time": int(k[0]) // 1000, "open": float(k[1]),
        "high": float(k[2]), "low": float(k[3]), "close": float(k[4]),
        "volume": float(k[5]),
    } for k in rows], columns=COLUMNS)


def fetch_range(symbol, start_ts, end_ts, session=None, retries=4,
                sleep_sec=0.12):
    """Pobiera świece 1h z [start_ts, end_ts] paginacją startTime.
    Zwraca DataFrame (może być pusty). Błędy HTTP po `retries` próbach
    propagują do wywołującego (jawna blokada, nie ciche zero)."""
    session = session or _session
    frames = []
    cursor = int(start_ts) * 1000
    end_ms = int(end_ts) * 1000
    while cursor <= end_ms:
        params = {"symbol": symbol, "interval": "1h", "limit": PAGE,
                  "startTime": cursor, "endTime": end_ms}
        last_err = None
        for attempt in range(retries):
            try:
                r = session.get(f"{config.BINANCE_BASE}/api/v3/klines",
                                params=params, timeout=config.REQUEST_TIMEOUT)
                r.raise_for_status()
                rows = r.json()
                last_err = None
                break
            except Exception as e:  # retry z backoffem; potem propagacja
                last_err = e
                time.sleep(min(2 ** attempt, 8))
        if last_err is not None:
            raise last_err
        if not rows:
            break
        frames.append(parse_klines(rows))
        cursor = int(rows[-1][0]) + 3600_000
        if len(rows) < PAGE:
            break
        if sleep_sec:
            time.sleep(sleep_sec)
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.concat(frames, ignore_index=True)
    return (df.drop_duplicates("open_time").sort_values("open_time")
            .reset_index(drop=True))


def history_path(out_dir, symbol):
    return os.path.join(out_dir, f"{symbol}_1h.csv")


def load_existing(path):
    if not os.path.exists(path):
        return pd.DataFrame(columns=COLUMNS)
    return pd.read_csv(path)


def backfill_symbol(symbol, start_ts, end_ts, out_dir):
    """Dociąga brakujący zakres jednego symbolu i zapisuje plik.
    Zwraca dict z FAKTYCZNYM zakresem pliku po zapisie."""
    path = history_path(out_dir, symbol)
    existing = load_existing(path)
    fetch_from = int(start_ts)
    if not existing.empty:
        fetch_from = max(fetch_from, int(existing["open_time"].max()) + 3600)
    new = pd.DataFrame(columns=COLUMNS)
    if fetch_from <= end_ts:
        new = fetch_range(symbol, fetch_from, int(end_ts))
    merged = (pd.concat([existing, new], ignore_index=True)
              .drop_duplicates("open_time").sort_values("open_time")
              .reset_index(drop=True))
    os.makedirs(out_dir, exist_ok=True)
    tmp = path + ".tmp"
    merged.to_csv(tmp, index=False)
    os.replace(tmp, path)
    return {"symbol": symbol, "candles": int(len(merged)),
            "from_ts": int(merged["open_time"].min()) if len(merged) else None,
            "to_ts": int(merged["open_time"].max()) if len(merged) else None,
            "new_candles": int(len(new)), "path": path}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--years", type=float, default=3.0)
    ap.add_argument("--symbols", default=",".join(config.CRYPTO_SYMBOLS))
    ap.add_argument("--end", type=int, default=None,
                    help="koniec zakresu (epoch s); domyślnie bieżąca godzina")
    ap.add_argument("--out", default=os.path.join(config.DATA_DIR, "history"))
    args = ap.parse_args(argv)
    end_ts = args.end or (int(time.time()) // 3600) * 3600
    start_ts = end_ts - int(args.years * 365.25 * 86400)
    start_ts = (start_ts // 3600) * 3600
    results = []
    for sym in [s.strip() for s in args.symbols.split(",") if s.strip()]:
        try:
            res = backfill_symbol(sym, start_ts, end_ts, args.out)
            res["status"] = "ok"
        except Exception as e:
            res = {"symbol": sym, "status": "error",
                   "detail": f"{type(e).__name__}: {e}"[:300]}
        results.append(res)
        print(res, flush=True)
    ok = [r for r in results if r.get("status") == "ok"]
    print(f"backfill: {len(ok)}/{len(results)} symboli ok; "
          f"zakres żądany {start_ts}..{end_ts}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
