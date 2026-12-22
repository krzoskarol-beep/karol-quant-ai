# AUDYT V4 — KAROL QUANT AI (gałąź audit-fixes, 2026-12-21/22)

Audyt niezależny ChatGPT wersji 43e009a (365 testów i 93% pokrycia pięciu
krytycznych modułów potwierdzone niezależnie; 48/48 nowych testów v3
przeszło w niezależnym środowisku) + zadania dodatkowe Karola.
Wszystko wyłącznie PAPER TRADING. Praca: 4 równoległe worktree
(CORE / STREAM / DATA / INFRA), scalanie sekwencyjne, zero konfliktów.

## Krok 0 — cleanroom v3 (domknięcie odbioru v3)

Za zgodą Karola (2026-12-21 17:08 CST) uruchomiono w izolowanym klonie
~/workspace/karol-quant-ai-cleanroom-v3 @ 43e009a:

- pełna suita pytest: **exit 0** (365 testów, 0 porażek);
- pełny cykl na czystej bazie (QUANT_DB_PATH do tmp): **175,6 s**,
  audit_all_ok=true, diagnostics_ok=true;
- cykl po restarcie na tej samej bazie: **11,5 s**, audit_all_ok=true;
  stan odtworzony: 112 portfeli, 66 453 świece, 1 164 decyzje,
  224 wyceny;
- degradacje sieciowe jawne: Binance Futures funding/OI HTTP 451.

Szczegóły dopisane do FINAL_VERIFICATION_V3.md.

## Wynik w skrócie

| Obszar | Wynik |
|---|---|
| P0-1 limit ekspozycji na planie fills | ZAMKNIĘTY — scenariusz audytu: było 30 030 USD, jest dokładnie 25 000 USD |
| P0-2 Emergency Stop strict bool | ZAMKNIĘTY — każda wartość nie-bool blokuje handel |
| P0-3 WebSocket stale data | ZAMKNIĘTY — TTL per instrument, odrzucanie stale/out-of-order/future/NaN |
| P0-4 niezgodność order book | ZAMKNIĘTY — mismatch symbolu/giełdy/kwotowania = REJECTED |
| Zad. 5 zimny start (dane rzeczywiste) | 435,3 s end-to-end na żywej sieci (COLD_START_V4.md) |
| Zad. 6 Docker | niedostępny w VM — weryfikacja statyczna + lokalna (jak v3) |
| Zad. 7 politycy — konserwatywny czas dostępności | ZAMKNIĘTY — data bez godziny = dostępność od następnego dnia 00:00 UTC |
| Zad. 8 historia ML | 3 lata świec 1h × 8 symboli = 210 392 świece, 0 luk/duplikatów |
| Zad. 9 spójne koszty | rozjazd benchmarków naprawiony; test spójności pilnuje |
| Zad. 10 soak | v3 kontynuowany; nowy soak 24 h dla wersji v4 uruchomiony |
| Zad. 11 red-team | 7 potwierdzonych błędów naprawionych (V4-INFRA-1..7) |
| Zad. 12 bramka ML | BEZ ZMIAN (zakaz Karola) |
| Zad. 13 przewaga strategii | NIE POTWIERDZONA — patrz ML_VALIDATION sekcja v4 |
| Testy po scaleniu | **430/430 orderbook, 39/39 zestaw legacy, 0 porażek** |

## P0-1 Limit ekspozycji na ostatecznym planie fills

Przyczyna: limit z v3 przycinał ilość PRZED planowaniem, po cenie
referencyjnej zlecenia, a equity brał z ostatniej kompletnej wyceny
(mogła być nieaktualna) albo z fallbacku cash + Σ qty × avg_price.
Scenariusz audytu (kapitał 100 000, limit 25%, ref 100, ask 120,
BUY qty=600): przycięcie do 250 szt. po ref, potem fills za
**30 030,00 USD** (250 × 120 + 30 prowizji) przy limicie 25 000.
Warianty: nieaktualna wycena 1 000 000 USD w bazie → 72 072 USD;
fallback avg_price → 60 060 USD.

Poprawka (broker.py): usunięto przedplanowe przycinanie, zależność od
historycznej wyceny i fallback avg_price. Nowy
`_enforce_plan_position_limit()` działa na OSTATECZNYM planie fills:
VWAP planu z rzeczywistych cen wykonania; koszt = VWAP × qty +
prowizje z filli; bieżące equity = gotówka + istniejąca pozycja w tym
symbolu po VWAP planu (inne symbole bez bieżącej ceny nie zawyżają
equity — kierunek bezpieczny); przycinanie per-fill, status PARTIAL;
poniżej minimum = REJECTED „limit ekspozycji".

Testy: tests/test_auditv4_p01_exposure.py (5). Po poprawce scenariusz
realizuje **dokładnie 25 000,00 USD**. Commit 70c2164.

## P0-2 Emergency Stop — dokładnie typ boolean

Przyczyna: `global_stop_active` kończył się `bool(parsed["active"])` —
`{"active": null}` (oraz "", [], {}, 0, 0.0) dawało False, czyli
handel otwarty przy nieprawidłowym stanie bezpieczeństwa.

Poprawka: `active` musi być `isinstance(active, bool)`; każda inna
wartość = STOP aktywny (fail-closed). Bez zmian: brak wiersza = brak
stopu; uszkodzony JSON / brak klucza / wyjątek odczytu bazy = stop.

Testy: tests/test_auditv4_p02_stop_bool.py (14): 10 wartości nie-bool
× blokada BUY i SELL, uszkodzony JSON, awaria odczytu (DROP TABLE),
bool false odblokowuje, bool true blokuje. Commit d2fb701.

## P0-3 WebSocket — nieaktualne dane nie aktywują zabezpieczeń

Przyczyna: `ws_stream._handle_ws_message` zapisywał cenę miniTicker
bez kontroli wieku/kolejności/przyszłości timestampu (pole E szło
tylko do statystyki latency), a NaN/inf przechodziły walidację
(`float("nan") <= 0` jest False). `run_stream.on_protection` używał
surowych cen strumienia jako triggera, wykonując po świeżej książce —
reprodukcja: zakup 100, trailing stop 94, opóźniony o 1 h ticker 80 →
sprzedaż po bidzie 99,99.

Poprawka: `ws_stream._accept_price()` — jedyna droga zapisu ceny:
walidacja data_quality.validate_price (NaN/inf, ≤0, brak ts, ts z
przyszłości > tolerancja 60 s, wiek > TTL), odrzucanie out-of-order
per instrument; TTL per instrument (domyślnie 30 s, nadpisywalne per
symbol); `fresh_prices()` — callbacki i heartbeat dostają tylko świeże
ceny; ceny REST też stemplowane i walidowane. `run_stream`:
wyodrębniony testowalny `make_on_protection(...)` — handler ignoruje
surowy argument cen, pracuje wyłącznie na `fresh_prices()`, pusty
świeży zestaw = brak akcji (fail-safe), przed wykonaniem capital
protection ponownie pobiera świeże ceny.

Testy: tests/test_auditv4_stream_stale.py (21), w tym dokładny
scenariusz audytu (stale ticker nie sprzedaje; świeży ticker <94
sprzedaje — kontrola pozytywna). Commit 1be6849.

## P0-4 Niezgodność order book ze zleceniem

Przyczyna: broker przekazywał książkę wprost do plan_fills, który nie
sprawdzał, czyjego symbolu/giełdy książka dotyczy — BUY BTCUSDT
wykonywał się na książce ETHUSDT.

Poprawka (broker.py): `_book_mismatch()` + kontrola w execute przed
planowaniem, dla książki jawnej i od providera: symbol książki ≠
symbol zlecenia → REJECTED (symbol niesie instrument i walutę
kwotowaną: BTCUSDT ≠ BTCUSDC ≠ ETHUSDT); giełda ≠ giełda zlecenia →
REJECTED; książka nie-dict → REJECTED. Bez fallbacku; powód trafia do
rekordu zlecenia. Książki bez pól symbol/exchange (np. BookSync.top())
nie są odrzucane za sam brak danych.

Testy: tests/test_auditv4_p04_book_mismatch.py (7): mismatch symbolu
BUY/SELL, giełdy, waluty kwotowanej, książka od providera, poprawna
książka przechodzi. Commit f178f38.

## Zadania dodatkowe

- **Zad. 5 (zimny start, dane rzeczywiste):** pełny run_cycle na
  czystej bazie, żywa sieć: **435,3 s**, audit_all_ok=true. Fazy: ML
  engine 234,4 s; copy refresh 88,5 s; universe 70,1 s; reszta < 15 s
  każda; rzeczywista część sieciowa pobierania ~8 s. Źródła OK:
  Binance Spot (Vision), Yahoo, CoinGecko, Hyperliquid, SEC EDGAR,
  politycy, mempool/blockchair, RSS. Degradacje jawne: Binance
  Futures 451 (funding/OI), House Stock Watcher S3 403, Solana RPC
  429, Binance WS 451. Szczegóły: COLD_START_V4.md. Wynik syntetyczny
  z v3 (1,58 s) dotyczył mockowanej części sieciowej i nie jest
  porównywalny end-to-end.
- **Zad. 6 (Docker):** `docker: command not found` w VM. Zweryfikowano
  statycznie Dockerfile/compose oraz lokalnie: build frontendu
  (npm ci + build OK), API poza Dockerem (TestClient: /health,
  /api/summary, /, /api/portfolios, /api/ranking, /assets — 200),
  cykl (zimny start wyżej), stream smoke 25 s (WS 451, backoff działa).
  NIE zweryfikowano: docker build, compose up, healthcheck w
  kontenerze — wymaga hosta z Dockerem.
- **Zad. 7 (politycy):** rekord tylko z datą → disclosed_at =
  następny dzień 00:00 UTC (konserwatywnie); pełne timestampy bez
  zmian. Test point-in-time: sygnał w dniu publikacji (nawet 23:59:59)
  transakcji nie widzi. Commit 6160ae8.
- **Zad. 8 (historia ML):** backfill_history.py; źródło: publiczny
  mirror data-api.binance.vision (api.binance.com = HTTP 451).
  8 symboli × 26 299 świec 1h, 2023-12-22 05:00 → 2026-12-21 23:00
  UTC, razem 210 392 świece; 0 luk >1h, 0 duplikatów, 0 nulli. Dane w
  data/history/ (gitignore — niecommitowane); zakresy w ML_VALIDATION.
- **Zad. 9 (koszty):** benchmarks.py liczył benchmarki BEZ kosztów
  przy strategii netto. Ujednolicono: per_side_cost_rate() = FEE_RATE
  0,1% + SLIPPAGE_RATE 0,05%; benchmarki netto; test spójności
  tests/test_auditv4_costs.py (5) pilnuje backtest/broker/ML
  (ROUND_TRIP_COST = 0,003). Commit aa05336.
- **Zad. 11 (red-team):** 7 potwierdzonych błędów, każdy: test padał
  przed → poprawka → zielony (tests/test_auditv4_infra.py, 10 testów;
  commit 5201ad9):
  1. /api/ranking i /api/equity-curve bez filtra complete=1 —
     niekompletna wycena udawała bieżącą;
  2. /api/summary liczył global_stop własną logiką fail-open (brak
     klucza → False, zły JSON → HTTP 500) — teraz broker.global_stop_active;
  3. protection.risk_limits_check fail-open przy brakującym portfelu
     i niekompletnej wycenie — teraz fail-closed dla BUY;
  4. protection.in_cooldown propagował wyjątek DB — teraz błąd
     odczytu = cooldown aktywny;
  5. copy_trading kupował dowolny coin z Hyperliquid jako coin+"USDT"
     bez weryfikacji instrumentu — teraz tylko config.CRYPTO_SYMBOLS;
  6. copy_trading: flip inwestora LONG→SHORT nie zamykał skopiowanego
     longa (desired liczono też z SHORT-ów) — teraz tylko LONG trzyma;
  7. run_cycle: decyzje na cache świec bez kontroli świeżości — teraz
     decision_market() filtruje do symboli ze świeżą ceną.
  Obserwacje niepotwierdzone (bez poprawek) zapisane w raporcie toru
  INFRA i w BUG_TRACKER (sekcja v4).
- **Zad. 13 (przewaga):** patrz ML_VALIDATION sekcja v4. ML: WF AUC
  0,56 i dodatni PnL/trade, ale holdout PnL/trade ujemny u wszystkich
  3 modeli mimo AUC 0,58–0,59 → bramka NIE; wszystkie modele zostają
  observation. Strategie cenowe na holdoucie: wszystkie ujemne po
  kosztach; MOM/TRD/BRK traciły mniej niż benchmarki długie
  (ekspozycja, nie przewaga); najlepsza gotówka. Bramki nie ruszano.
