"""Backfill historii świec 1h z publicznych archiwów Binance Vision.

Uzupełnia tabelę `candles` pełną historią 1h dla symboli z
config.CRYPTO_SYMBOLS wraz z kolumną `taker_buy_volume` (pole 9 klines),
której oczekuje lab_sosnoff (strategies.py). Źródło to STATYCZNE pliki
(data.binance.vision) — celowo NIE używamy REST /api/v3/klines, bo masowy
backfill przez REST kończył się HTTP 429.

Zakres: miesięczne archiwa od debiutu pary do 2026-11 włącznie; grudzień
2026 z archiwów dziennych (o ile już opublikowane). Pobieranie równoległe
(8 wątków), zapis sekwencyjny per plik. Skrypt jest idempotentny
(INSERT OR REPLACE po kluczu (symbol, interval, open_time)) — można go
bezpiecznie ponawiać; braki pojedynczych plików są logowane, a nie
przerywają całości.

UWAGA na skalę czasu: istniejąca baza trzyma open_time w SEKUNDACH
(market_data.fetch_binance_klines robi int(k[0]) // 1000), natomiast pliki
Binance Vision mają open_time w ms (starsze) albo µs (nowsze). Tutaj
normalizujemy do sekund, zgodnie z istniejącymi danymi.

Użycie:  python3 backfill_history.py [--symbols BTCUSDT,ETHUSDT]
Tylko PAPER TRADING — skrypt wyłącznie zapisuje dane rynkowe do bazy.
"""
import argparse
import csv
import io
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

import config
import db

BASE = "https://data.binance.vision/data/spot"
INTERVAL = "1h"
END_MONTH = (2026, 11)          # ostatni pełny miesiąc w archiwach monthly
DAILY_FROM = date(2026, 12, 1)  # grudzień 2026 z archiwów daily
DAILY_TO = date(2026, 12, 30)
WORKERS = 8

# Pierwszy miesiąc archiwum monthly per symbol (z zapasem przed debiutem
# pary USDT na Binance spot; pliki 404 przed debiutem są pomijane).
START_MONTHS = {
    "BTCUSDT": (2017, 8),
    "ETHUSDT": (2017, 8),
    "XRPUSDT": (2018, 4),
    "ADAUSDT": (2018, 3),
    "DOGEUSDT": (2019, 6),
    "LINKUSDT": (2018, 12),
    "SOLUSDT": (2020, 7),
    "AVAXUSDT": (2020, 8),
}

INSERT_SQL = (
    "INSERT OR REPLACE INTO candles "
    "(symbol, interval, open_time, open, high, low, close, volume, taker_buy_volume) "
    "VALUES (?,?,?,?,?,?,?,?,?)"
)


def months_between(start, end):
    y, m = start
    while (y, m) <= end:
        yield y, m
        m += 1
        if m == 13:
            y, m = y + 1, 1


def to_seconds(v):
    """Binance Vision: ms (starsze pliki) albo µs (nowsze) -> sekundy bazy."""
    if v >= 10**14:      # µs
        return v // 1_000_000
    if v >= 10**11:      # ms
        return v // 1000
    return v             # już sekundy


def parse_kline_csv(raw_text):
    """Parsuje CSV z zipu Binance Vision -> lista krotek pod INSERT_SQL."""
    rows = []
    reader = csv.reader(io.StringIO(raw_text))
    for parts in reader:
        if not parts or len(parts) < 10:
            continue
        try:
            open_time = to_seconds(int(float(parts[0])))
        except ValueError:
            continue  # wiersz nagłówka w nowszych plikach
        if open_time % 3600 != 0:
            continue  # niepełna / obca granulacja — pomijamy
        try:
            rows.append((open_time, float(parts[1]), float(parts[2]),
                         float(parts[3]), float(parts[4]), float(parts[5]),
                         float(parts[9])))
        except ValueError:
            continue
    return rows


def download_zip_rows(url):
    """Zwraca (rows, status): status 'ok' | 'missing' | 'error'."""
    for attempt in (1, 2):
        try:
            r = requests.get(url, timeout=60, headers=config.HTTP_HEADERS)
            if r.status_code == 404:
                return None, "missing"
            r.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                name = zf.namelist()[0]
                text = zf.read(name).decode("utf-8")
            return parse_kline_csv(text), "ok"
        except Exception as e:  # logujemy i kontynuujemy całość
            if attempt == 2:
                print(f"  ! błąd pobierania {url}: {e}", flush=True)
                return None, "error"
    return None, "error"


class BatchWriter:
    """Zapis w dużych transakcjach (~20k wierszy/commit).

    Pojedynczy commit na plik miesięczny oznaczał fsync co ~744 wiersze —
    na wolnym dysku VM to ~80 wierszy/s. Duże transakcje + synchronous=NORMAL
    (tylko na połączeniu backfillu) podnoszą przepustowość o rzędy wielkości,
    a lock zapisu jest zwalniany co ~20k wierszy, więc cykle crona
    (busy_timeout 30 s) nie powinny wygasnąć.
    """

    def __init__(self, conn, chunk=20000):
        self.conn = conn
        self.chunk = chunk
        self.pending = 0
        self.in_tx = False

    def add(self, symbol, rows):
        if not rows:
            return 0
        if not self.in_tx:
            self.conn.execute("BEGIN IMMEDIATE")
            self.in_tx = True
        self.conn.executemany(
            INSERT_SQL,
            [(symbol, INTERVAL, ot, o, h, l, c, v, tbv)
             for (ot, o, h, l, c, v, tbv) in rows])
        self.pending += len(rows)
        if self.pending >= self.chunk:
            self.flush()
        return len(rows)

    def flush(self):
        if self.in_tx:
            self.conn.execute("COMMIT")
            self.in_tx = False
            self.pending = 0


def fetch_all(urls):
    """Pobiera równolegle; zwraca listę (url, rows, status) w kolejności wejścia."""
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = list(ex.map(download_zip_rows, urls))
    return list(zip(urls, [r for r, _ in results], [s for _, s in results]))


def backfill_symbol(conn, symbol, writer):
    start = START_MONTHS.get(symbol, (2017, 8))
    months = list(months_between(start, END_MONTH))
    urls = [(f"{BASE}/monthly/klines/{symbol}/{INTERVAL}/"
             f"{symbol}-{INTERVAL}-{y:04d}-{m:02d}.zip", f"{y:04d}-{m:02d}")
            for (y, m) in months]
    total = 0
    seen_first = False
    missing_after_start = []
    skipped_before_start = 0
    fetched = fetch_all([u for u, _ in urls])
    label = {u: lab for u, lab in urls}
    for url, rows, status in fetched:
        lab = label[url]
        if status == "missing":
            if seen_first:
                missing_after_start.append(lab)
            else:
                skipped_before_start += 1
            continue
        if status == "error":
            missing_after_start.append(lab + "(error)")
            continue
        seen_first = True
        total += writer.add(symbol, rows)
    # grudzień 2026 — archiwa dzienne
    days = []
    d = DAILY_FROM
    while d <= DAILY_TO:
        days.append(d)
        d += timedelta(days=1)
    durls = [(f"{BASE}/daily/klines/{symbol}/{INTERVAL}/"
              f"{symbol}-{INTERVAL}-{d.isoformat()}.zip", d.isoformat())
             for d in days]
    daily_missing = []
    fetched = fetch_all([u for u, _ in durls])
    dlabel = {u: lab for u, lab in durls}
    for url, rows, status in fetched:
        if status == "ok":
            total += writer.add(symbol, rows)
        else:
            daily_missing.append(dlabel[url])
    writer.flush()
    print(f"[{symbol}] wstawiono/zaktualizowano {total} świec; "
          f"pominięte przed debiutem: {skipped_before_start}; "
          f"braki monthly po starcie: {missing_after_start or 'brak'}; "
          f"braki daily XII: {daily_missing or 'brak'}", flush=True)
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default=None,
                    help="lista po przecinku; domyślnie config.CRYPTO_SYMBOLS")
    args = ap.parse_args()
    symbols = (args.symbols.split(",") if args.symbols
               else list(config.CRYPTO_SYMBOLS))
    conn = db.connect()
    db.init_db(conn)  # zapewnia migrację 6 (kolumna taker_buy_volume)
    conn.execute("PRAGMA synchronous=NORMAL")  # tylko połączenie backfillu
    writer = BatchWriter(conn)
    grand = 0
    for sym in symbols:
        grand += backfill_symbol(conn, sym, writer)
    print(f"RAZEM: {grand} świec")
    for sym in symbols:
        r = conn.execute(
            "SELECT COUNT(*), MIN(open_time), MAX(open_time), "
            "SUM(CASE WHEN taker_buy_volume IS NOT NULL THEN 1 ELSE 0 END) "
            "FROM candles WHERE symbol=? AND interval=?",
            (sym, INTERVAL)).fetchone()
        print(f"[{sym}] baza po backfillu: {r[0]} świec 1h, "
              f"taker_buy_volume w {r[3]} wierszach")
    return 0


if __name__ == "__main__":
    sys.exit(main())
