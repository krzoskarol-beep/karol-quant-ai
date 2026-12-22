# BUG TRACKER — Audyt v2 (gałąź audit-fixes, 2026-12-21)

Punkt startu: 487dc6b, 252 testy zielone. Koniec: 317 testów, 0 porażek.
Metoda każdego błędu: reprodukcja → test padający → poprawka → test zielony →
regresja → commit + push. Commity: batch 1 = c1e7673 (lok.) / e26b05a (zdalny),
batch 2 = 4ae3d2d, batch 3 = 3a1ed0c, batch 4 = 9e4634c, batch 5 = d198b28,
batch 6 = 61a90dc; pushe zbiorcze: e26b05a, fd0edf7, 61c0998.

| ID | Priorytet | Przyczyna | Poprawka | Test | Przed | Po | Status |
|---|---|---|---|---|---|---|---|
| DOC-1 | P3 | FINAL_VERIFICATION/STATUS: HEAD=f1cfcea2, etapy 10–13 rzekomo nieopublikowane; faktycznie 487dc6b zawiera etapy 1–13 + snapshoty | AUDIT_V2.md prostuje stan | weryfikacja git log | dokumenty fałszywe | zgodne z repo | ZAMKNIĘTY |
| P0-1 | P0 | broker.execute: plan SELL z order book nieprzycinany do pozycji; sprzedaż bez pozycji = TypeError; fikcyjna gotówka | przycinanie planu do pozycji w transakcji BEGIN IMMEDIATE + przeliczenie prowizji; _apply_sell: ValueError przy nadwyżce | test_auditv2_p0_broker.py (10) + property | 5 testów pada (cash 200 489,80 za 2 BTC przy 1 BTC) | wszystkie zielone; współbieżne SELL-e = dokładnie posiadana ilość | ZAMKNIĘTY |
| P0-2 | P0 | brak centralnej walidacji danych: latest_prices bez TTL, fetch_book połykał uszkodzone odpowiedzi, plan_fills na pustej/crossed/starej książce | data_quality.py (validate_price/validate_book, TTL, status jakości); latest_prices_with_quality; fetch_book waliduje i rzuca; plan_fills odrzuca złą książkę | test_auditv2_p0_data_copy.py (18 testów P0-2) | 19 padających w pliku (z P0-6/7) | zielone | ZAMKNIĘTY |
| P0-3 | P0 | run_cycle wywoływał Capital Protection na niekompletnej wycenie; snapshot_equity zapisywał niekompletną wycenę jak świeżą | run_cycle pomija CP przy complete=False (główne + main_copy); snapshot tylko z kompletnej wyceny | testy wyceny w test_auditv2_p0_broker.py + regresja stage4 | CP działał na częściowych danych | CP pomijany, brak fałszywych triggerów | ZAMKNIĘTY |
| P0-4 | P0 | global_stop tylko ustawiany przez API; broker.execute go nie czytał | broker.global_stop_active() w execute(): STOP blokuje BUY i SELL na wszystkich ścieżkach; stan w bazie przetrwa restart | test_emergency_stop_blocks_buy_and_sell_and_survives_reconnect | transakcje przechodziły przy STOP | zero transakcji przy STOP | ZAMKNIĘTY |
| P0-5 | P0 | cooldown sprawdzany tylko w pętli strategii (BUY); copy/stream mogły odkupić po flash crashu | execute() odrzuca BUY przy aktywnym cooldownie portfela (centralnie) | test_cooldown_blocks_buy_allows_sell + test flash crash (P1-14) | odkup możliwy | odkup zablokowany, SELL dozwolony | ZAMKNIĘTY |
| P0-6 | P0 | copy: wyjątek snapshotu inwestora → pozycja znikała z `desired` → fałszywe COPY_SELL; pochodzenie pozycji przez zawsze-NULL investor_trade_id | stany snapshotu OK/ERROR; zamknięcie tylko przy OK u wszystkich posiadaczy symbolu (_copy_holders przez copy_events JOIN orders); dropped z rankingu ≠ zamknięcie; walidacja odpowiedzi Hyperliquid | 8 testów P0-6 | awaria API = sprzedaż | awaria = brak sprzedaży; potwierdzone [] = sprzedaż | ZAMKNIĘTY |
| P0-7 | P0 | limit copy liczony per inwestor: 5 × 25% = do 125% equity na aktywie | agregacja per symbol przed wykonaniem: target = min(Σ share, 25% equity) − wartość otwartej pozycji; jeden zakup na symbol | 3 testy P0-7 | zakupy 100 000 USD przy equity 100 000 | suma ≤ 25% equity | ZAMKNIĘTY |
| P0-8 | P0 | ML leakage: foldy na wierszach pooled danych, embargo w wierszach (≈H/8 świec), brak purge, kalibracja cv=3 (losowa) | _time_folds: granice na unikalnych ts, purge okien etykiet, embargo ≥ H świec (łącznie ts+2H<test_start), kalibracja chronologiczna prefit 80/20, holdout 15% poza WF i wyborem championa | test_auditv2_ml_leakage.py (10): 8 padało przed | przerwa foldów 3 h < 4 h; 4 próbki/fold z oknem w teście; cv=3 | przerwa 9 h ≥ 4 h; brak wspólnych ts; cv='prefit' | ZAMKNIĘTY |
| P1-9 | P1 | brak niezależnej księgi PnL; realized PnL liczony ad hoc | ledger.py: FIFO realized/unrealized PnL, turnover (Decimal) | test_auditv2_p1_financial.py | brak modułu | round-trip: cash−kapitał == realized (±0,02) | ZAMKNIĘTY |
| P1-10 | P1 | reconcile istniał, ale bez testu wykrywania duplikatów | test wstrzykniętego duplikatu + protokół incydentu audytora (był) | test_reconcile_detects_injected_duplicate | — | rozbieżność wykrywana | ZAMKNIĘTY |
| P1-11 | P1 | wyjątek plan_fills → cichy fallback do legacy w środku trybu orderbook | config.EXECUTION_MODE (domyślnie orderbook); błąd/brak książki = REJECTED z powodem; legacy tylko jawnie, oznaczany | test_auditv2_p1_execution_mode.py (3) | mieszane modele w wynikach | zero cichego fallbacku | ZAMKNIĘTY |
| P1-12/13 | P1 | odporność/idempotencja częściowo pokryte | testy: współbieżne SELL-e, ponowienia decyzji (5× = 1 zlecenie), property-based sekwencje | p0_broker + p3_property | — | zielone | ZAMKNIĘTY |
| P1-14 | P1 | brak testów ochrony na lukach/braku płynności | testy: gap-down przez trailing stop, brak ceny = zero akcji, flash crash + cooldown, limit dzienny, próg CP nigdy nie spada | test_auditv2_p1_protection.py (5) | — | zielone (zachowanie kodu było poprawne) | ZAMKNIĘTY |
| P1-15 | P1 | API total_equity z najnowszych wycen bez filtra complete; dashboard bez statusu danych | API: tylko complete=1 + data_quality + execution_mode; dashboard: karta statusu danych | regresja stage11/13 + inspekcja | częściowa wycena jako bieżąca | spójny mechanizm wyceny | ZAMKNIĘTY |
| P2-16 | P2 | walk-forward nieszczelny | jak P0-8 | ml_leakage | — | — | ZAMKNIĘTY |
| P2-17 | P2 | brak benchmarków strategii | benchmarks.py: B&H, BTC, equal-weight, gotówka, SMA baseline; brak danych = 'no_data' | test_benchmarks_present | brak | raport kompletny | ZAMKNIĘTY |
| P2-18 | P2 | metryki niepełne (brak Calmar/win rate/CI) | compute_stats: Calmar, win rate (FIFO), expectancy CI95, turnover, niezależne transakcje | test_metrics_calmar_winrate_turnover_ci | brak kluczy | komplet metryk netto | ZAMKNIĘTY |
| P2-19 | P2 | ryzyko selekcji spośród 100 portfeli | deflated Sharpe + MIN_TRADES w rankingu (było); odnotowano w FINANCIAL_VALIDATION | rank_strategies (stage) | — | udokumentowane | ZAMKNIĘTY |
| P2-20 | P2 | awans championa bez warunku AUC | _promotion_decision: pnl/trade > champion ORAZ auc_oos ≥ champion−0,02, powód odrzucenia w raporcie | test bramki awansu (ml_leakage) | awans tylko po PnL | bramka podwójna | ZAMKNIĘTY |
| P2-21 | P2 | weryfikacja modułów | whale/news/copy/sentyment: realne źródła udokumentowane (AUDIT_V2); moduł polityków NIE istnieje → P2-GAP-1 | inspekcja kodu | — | udokumentowane | ZAMKNIĘTY (z luką) |
| P2-22 | P2 | ślad decyzji | decisions: decision_id + evidence + source; ewaluacja po fakcie (counterfactual, evaluate_votes) — istniało, zweryfikowano | stage8/stage12 | — | zweryfikowane | ZAMKNIĘTY |
| P2-GAP-1 | P2 | brak modułu aktywności polityków (specyfikacja) | brak — poza zakresem naprawczym; wymaga decyzji o źródle danych | — | — | — | OTWARTY (luka specyfikacji, nie błąd) |
| P3-23 | P3 | zimny start >900 s (FINAL_VERIFICATION) | profilowanie: czas zdominowany przez sieciowy backfill świec i trening ML, nie pętlę decyzyjną; szczegóły PERFORMANCE_REPORT.md | pomiar cleanroom | >900 s | patrz PERFORMANCE_REPORT | CZĘŚCIOWO (pomiar środowiskowy) |
| P3-24 | P3 | weryfikacja 112 portfeli | test: 12 głównych (+kopia) + 100 lab; reconcile i wycena każdego | test_auditv2_p3_portfolios.py | — | 112/112 OK | ZAMKNIĘTY |
| P3-25 | P3 | odporność na awarie | soak z iniekcją crashy; testy fault: stale/429/uszkodzone odpowiedzi (P0-2/P0-6); backup/restore zweryfikowany (stage10) | soak + stage10/12 | — | zielone | ZAMKNIĘTY |
| P3-26 | P3 | higiena repo | .gitignore runtime; skan sekretów czysty; audit-snapshot 136 MB zostaje (dowód audytu) z rekomendacją archiwizacji | inspekcja git | — | udokumentowane | ZAMKNIĘTY |
| P3-27 | P3 | Docker/CI | Dockerfile/compose/CI istniały; Docker niedostępny w VM (statyczna weryfikacja); CI bez uprawnień Workflows — lokalny odpowiednik = pełna regresja w 2 klonach | FINAL_VERIFICATION_V2 | — | udokumentowane ograniczenie | CZĘŚCIOWO (środowisko) |
| P3-28 | P3 | rodzaje testów | regresja 317; property-based (losowe sekwencje brokera); fault injection (soak crash co ~50 iter.); współbieżność (SELL ×2 połączenia) | test_auditv2_p3_property.py i in. | 252 | 317 | ZAMKNIĘTY |
| P3-29 | P3 | audyt poza listą | przegląd: API liczyło equity bez complete (→P1-15); komunikat „fallback legacy" w run_cycle (poprawiony); brak innych potwierdzonych błędów poza listą | inspekcja | — | — | ZAMKNIĘTY |
| PUSH-1 | infra | git push HTTPS bez poświadczeń; gh niezalogowane | kanał MCP push-files (zatwierdzony) | pushe e26b05a/fd0edf7/61c0998 | blokada | działa | ZAMKNIĘTY |

## Znane ograniczenia (nie błędy)

- Książki zleceń ze strumienia WS (ws_stream.BookSync) nie mają timestampa —
  walidacja świeżości ich nie odrzuca (ok_no_timestamp); książki z REST
  (fetch_book) mają ts i są w pełni walidowane. Dodanie ts do BookSync to
  rekomendowana kolejna zmiana.
- Stan STALE snapshotu copy jest traktowany jak ERROR (snapshot_positions nie
  zwraca wieku danych) — zachowawczo i bezpiecznie.
- Historyczne metryki ML sprzed P0-8 są niewiarygodne; modele wymagają
  retreningu na poprawionym walk-forward.

---

# BUG TRACKER — Audyt v3 (2026-12-21, audyt niezależny ChatGPT wersji 61c0998)

Punkt startu: 61c0998 + dokumentacja v2 (zdalnie 8ee4b17), 317 testów.
Commity v3 (lokalne, przed pushem zbiorczym): CORE 9e9d372, 50657c5;
ML 695a47e; INFRA bc4af0d, 830c459; merge: f5e7854 (core), d0f0ba8 (infra).

| ID | Priorytet | Przyczyna | Poprawka | Test | Przed | Po | Status |
|---|---|---|---|---|---|---|---|
| V3-P0-1 | P0 | ścieżki execute() bez book (copy, CP cycle/stream, trailing stop, loss-limit) odrzucane w domyślnym trybie orderbook; conftest wymuszał legacy i maskował błąd | broker.set_book_provider (domyślnie execution_engine.fetch_book), świeża książka przed transakcją, brak książki = REJECTED bez fallbacku; BookSync.top() zwraca ts; CP raportuje zamknięcie tylko po fillach (closed/partial/failed) | test_auditv3_core.py: 9 testów P0-1 (copy buy, CP sell, CP stream sell, trailing stop, brak providera, provider rzuca, priorytet jawnej książki, ts BookSync, helper CP) | FAIL (odrzucenia COPY BUY / CP SELL / CP STREAM SELL / TRAILING STOP SELL) | PASS | ZAMKNIĘTY |
| V3-P0-2 | P0 | broker nie egzekwował max_position_pct (kupił BTC za 60 000 przy kapitale 100 000 i limicie 25%) | limit w execute() w BEGIN IMMEDIATE: allowance = pct × equity_ref − wartość symbolu; przycięcie notional/qty; < MIN_ORDER = reject „limit ekspozycji" | test_p02_buy_60k_trimmed_to_25pct + topup/at-limit/qty | FAIL (pozycja 60 000) | PASS (pozycja ≤ 25 000) | ZAMKNIĘTY |
| V3-P0-3 | P0 | plan_fills walidował książkę bez require_timestamp — ts=0 / brak ts przechodziły | validate_book(..., require_timestamp=True) w plan_fills; testy na kontrolowanych świeżych ts | test_p03_plan_fills_rejects_ts_zero / _missing_ts / _stale_ts / _accepts_fresh_ts | FAIL dla ts=0 i brak ts | PASS | ZAMKNIĘTY |
| V3-P0-4 | P0 | odpowiedź Hyperliquid {} traktowana jako potwierdzone zamknięcie pozycji (brak assetPositions = zero) | brak klucza assetPositions = ValueError → snapshot ERROR → brak sprzedaży; jawne [] nadal = zero; test utrwalający błąd przepisany | test_p04_empty_object_response_is_error, test_p04_empty_object_snapshot_does_not_close_copy | FAIL ({} zamykało pozycje) | PASS | ZAMKNIĘTY |
| V3-P0-5 | P0 | ML leakage przez luki: etykiety shift(-horizon) na wierszach; po luce 12 h etykiety sprzed luki sięgały cen po luce | etykiety czasowe z label_end_ts (świeca docelowa ts == t+horizon×interwał); próbki przecinające luki odrzucane; purge/embargo od label_end_ts, także w kalibracji; zwroty PnL czasowe | test_auditv3_ml.py: scenariusz audytu (ETH −12 h przed T, close ×5 po T) | FAIL — zmieniały się dokładnie 4 etykiety treningowe | PASS — 0 zmian etykiet; 4 próbki odrzucone | ZAMKNIĘTY |
| V3-P0-6 | P0 | global_stop_active() fail-open: błąd odczytu / uszkodzony JSON → False → zakupy przechodziły przy uszkodzonym stanie STOP | fail-closed: uszkodzony JSON / nie-dict / brak 'active' / błąd odczytu = STOP aktywny; brak wiersza = brak stopu; cooldown analogicznie fail-closed | test_p06_corrupt_json_stop_blocks_buy + 4 testy wariantów | FAIL (zakup przy uszkodzonym STOP) | PASS | ZAMKNIĘTY |
| V3-P8 | P2 | pierwszy model awansował na championa automatycznie (brak championa), mimo AUC 0,4525 | bramka bezwzględna: ≥10 transakcji OOS, AUC OOS ≥ 0,52, PnL/trade > 0 po kosztach; niespełnienie = status observation z powodem | test_auditv3_ml.py (5 testów bramki) | FAIL (awans bez przewagi) | PASS; na danych rzeczywistych żaden model nie spełnia bramki | ZAMKNIĘTY |
| V3-P7 | P3 | Dockerfile nie kopiował frontendu — dashboard bez UI w obrazie | build wieloetapowy node:20-slim → frontend/dist kopiowany do obrazu python; .dockerignore | test_auditv3_docker.py (2) + lokalny npm build + FastAPI TestClient 200 | FAIL (brak frontendu w Dockerfile) | PASS (statycznie + build lokalny; docker build wymaga hosta z Dockerem) | ZAMKNIĘTY (ograniczenie środowiska) |
| V3-P9 | P1 | suita testów w trybie legacy maskowała konfigurację produkcyjną; brak pełnego E2E | conftest: domyślnie orderbook + syntetyczny provider książki; conn_legacy tylko dla testów legacy; przebieg legacy osobno (39 passed); nowy test_auditv3_e2e.py z asercjami liczbowymi i restartem | pełna suita w orderbook + test_e2e_orderbook_full_cycle_and_restart | suita zielona tylko w legacy | suita zielona w orderbook; E2E PASS | ZAMKNIĘTY |
| V3-P10a | P2 | brak modułu aktywności polityków (P2-GAP-1 z v2) | politicians.py: źródła publiczne/bezpłatne (mirror PTR House Clerk; S3 Stock Watcher obecnie 403 — obsłużone jako błąd źródła), tabela politician_trades (migracja 6), sygnał wyłącznie po disclosed_at <= as_of, rejestracja w run_cycle (throttle 6 h, flaga QUANT_POLITICIANS_ENABLED) | test_auditv3_politicians.py (6): idempotencja, point-in-time, błąd HTTP, agregacja | brak modułu | PASS; na żywo zapisano 2933 transakcje | ZAMKNIĘTY |
| V3-P10b | P3 | zimny start >900 s: sekwencyjne pobieranie sieciowe per symbol | ThreadPoolExecutor (≤8) w refresh_crypto/refresh_macro i kontekście cyklu; deterministyczna kolejność, izolacja błędów; separacja treningu ML świadomie niewdrożona (zmienia semantykę cyklu) | test_auditv3_parallel_fetch.py (3) + pomiar porównawczy | część sieciowa 11,42 s (mock 0,30 s/wywołanie) | 1,58 s (~7×) | ZAMKNIĘTY (pomiar porównawczy części sieciowej) |

# BUG TRACKER — Audyt v4 (2026-12-21/22, audyt niezależny ChatGPT wersji 43e009a)

| ID | Priorytet | Przyczyna | Poprawka | Test | Wynik przed | Wynik po | Commit | Status |
|---|---|---|---|---|---|---|---|---|
| V4-P0-1 | P0 | limit ekspozycji liczony przed planowaniem, po cenie referencyjnej; equity ze starej wyceny lub fallbacku avg_price | `_enforce_plan_position_limit()` na ostatecznym planie fills: VWAP + prowizje, equity = gotówka + pozycja w symbolu po VWAP planu; usunięto fallback avg_price i zależność od historycznej wyceny | test_auditv4_p01_exposure.py (5) | FAIL: 30 030,00 USD przy limicie 25 000 (warianty: 72 072 / 60 060 USD) | PASS: dokładnie 25 000,00 USD | 70c2164 | ZAMKNIĘTY |
| V4-P0-2 | P0 | `global_stop_active`: `bool(parsed["active"])` — null/""/[]/{}/0/0.0 = stop nieaktywny | wymagany `isinstance(active, bool)`; każda inna wartość = STOP (fail-closed) | test_auditv4_p02_stop_bool.py (14) | FAIL: 6 wariantów falsy nie-bool otwierało handel | PASS 14/14 | d2fb701 | ZAMKNIĘTY |
| V4-P0-3 | P0 | ws_stream zapisywał ceny miniTicker bez kontroli ts (wiek/kolejność/przyszłość), NaN/inf przechodziły; on_protection triggerował ochronę surową ceną strumienia | `_accept_price()`: validate_price + TTL per instrument + out-of-order; `fresh_prices()`; `make_on_protection` tylko na świeżych cenach, pusty zestaw = brak akcji | test_auditv4_stream_stale.py (21) | FAIL: opóźniony ticker 80 USD sprzedał pozycję po 99,99 przy stopie 94 | PASS: stale nie sprzedaje; świeży <94 sprzedaje | 1be6849 | ZAMKNIĘTY |
| V4-P0-4 | P0 | plan_fills/broker nie sprawdzał, czy książka dotyczy zlecenia (BUY BTCUSDT na książce ETHUSDT) | `_book_mismatch()` w execute przed planowaniem (książka jawna i od providera): symbol/giełda/kwotowanie ≠ = REJECTED, bez fallbacku | test_auditv4_p04_book_mismatch.py (7) | FAIL: 6/7 wariantów niezgodności wykonywało się | PASS 7/7 | f178f38 | ZAMKNIĘTY |
| V4-INFRA-1 | P1 | /api/ranking i /api/equity-curve bez filtra complete=1 — niekompletna wycena jako bieżąca | filtr complete=1 w obu zapytaniach | test_auditv4_infra.py | FAIL | PASS | 5201ad9 | ZAMKNIĘTY |
| V4-INFRA-2 | P1 | /api/summary: własna logika global_stop fail-open (brak klucza → False; zły JSON → HTTP 500) | broker.global_stop_active(conn) | test_auditv4_infra.py | FAIL | PASS | 5201ad9 | ZAMKNIĘTY |
| V4-INFRA-3 | P1 | protection.risk_limits_check fail-open przy brakującym portfelu / niekompletnej wycenie | fail-closed dla BUY (breach portfolio_missing/valuation_incomplete) | test_auditv4_infra.py | FAIL | PASS | 5201ad9 | ZAMKNIĘTY |
| V4-INFRA-4 | P1 | protection.in_cooldown propagował wyjątek DB | błąd odczytu = cooldown aktywny | test_auditv4_infra.py | FAIL | PASS | 5201ad9 | ZAMKNIĘTY |
| V4-INFRA-5 | P1 | copy_trading kupował dowolny coin z Hyperliquid jako coin+USDT bez weryfikacji instrumentu | tylko config.CRYPTO_SYMBOLS, reszta pomijana z logiem | test_auditv4_infra.py | FAIL | PASS | 5201ad9 | ZAMKNIĘTY |
| V4-INFRA-6 | P1 | copy_trading: flip inwestora LONG→SHORT nie zamykał skopiowanego longa | desired tylko z pozycji LONG | test_auditv4_infra.py | FAIL | PASS | 5201ad9 | ZAMKNIĘTY |
| V4-INFRA-7 | P1 | run_cycle: decyzje na cache świec bez kontroli świeżości przy padniętym refresh | decision_market() — decyzje tylko na symbolach ze świeżą ceną | test_auditv4_infra.py | FAIL | PASS | 5201ad9 | ZAMKNIĘTY |
| V4-DATA-7 | P1 | politycy: rekord z samą datą dostępny od północy UTC dnia publikacji | disclosed_at = następny dzień 00:00 UTC dla rekordów tylko z datą | test_auditv3_politicians.py (9 po rozbudowie) | FAIL (3 testy) | PASS | 6160ae8 | ZAMKNIĘTY |
| V4-DATA-9 | P1 | benchmarks.py liczył benchmarki bez kosztów przy strategii netto | per_side_cost_rate() = FEE+SLIPPAGE z config; benchmarki netto; test spójności kosztów | test_auditv4_costs.py (5) | FAIL | PASS | aa05336 | ZAMKNIĘTY |

## Obserwacje red-team niepotwierdzone (bez poprawek, v4)
- copy sizing: brak account_value inwestora → share=0,1 z urzędu (założenie, nie dowód błędu).
- triggery position_protections (flash-crash/TP/BE) liczone na cenie referencyjnej świecy, wykonanie po książce brokera (książka = backstop).
- limity daily/weekly loss bez snapshotu sprzed okresu nie mają bazy porównania.
- książka w kontekście cyklu pobierana raz na cykl — świeżość przy wykonaniu egzekwuje plan_fills (TTL 60 s).
- docker-compose: api depends_on cycle bez warunku health; brak montowania reports/logs w api (kosmetyka operacyjna).
- poza zakresem v4: analytics_plus.benchmarks() i protection_backtest.py (fee bez slippage) — osobne funkcje analityczne, nie ścieżka wykonania.
