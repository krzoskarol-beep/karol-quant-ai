# AUDIT — POSTĘP NAPRAW (po niezależnym audycie repo)

Start: 2026-12-20. Gałąź robocza GitHub: `audit-fixes` (z main @ d8c21d2).
Zasady: praca na istniejącym kodzie, tylko PAPER TRADING, testy wyłącznie na
odizolowanej bazie testowej, migracje addytywne z backupem.

## Środowisko (zweryfikowane)
- Python 3.12.3; venv projektu `.venv`: scikit-learn 1.10.0, fastapi, pytest,
  coverage, websocket-client, psutil, hypothesis — zainstalowane.
- Node v24.22.1 + npm 10.9.4 dostępne (dashboard React+TS możliwy).
- Docker: BRAK w VM (pliki przygotować, weryfikacja statyczna).
- systemd jest PID 1, ale `systemctl --user` bez busa — realny mechanizm
  usług: skrypty startowe + cron @reboot (udokumentować uczciwie).
- Źródła danych (test na żywo): Kraken depth OK, Coinbase book OK,
  mempool.space OK, SEC EDGAR OK, Binance depth OK (wcześniej),
  Hyperliquid leaderboard: timeout przy 15 s (ponowić z dłuższym timeoutem),
  ETH publicnode RPC: timeout (sprawdzić inne endpointy).

## Etapy
- [x] Etap 1 — księgowość: idempotencja, Decimal, equity bez fallbacku, reconcile, budżet+prowizja
- [x] Etap 2 — silnik order book (execution_engine.py)
- [x] Etap 3 — streaming 24/7 (ws_stream.py przebudowa)
- [x] Etap 4 — ochrona zysków A–H równolegle + nowe mechanizmy + backtest wariantów
- [x] Etap 5 — copy trading (Hyperliquid, EDGAR 13F/Form 4)
- [x] Etap 6 — whale tracking (mempool.space/blockchain.info, ETH RPC, stablecoin flows)
- [x] Etap 7 — ML: sklearn (logreg/RF/GBM/ensemble), champion/challenger; xgb/lgbm/catboost niedostępne (PyPI blokuje proxy — kod je obsłuży, gdy się pojawią)
- [x] Etap 8 — agenci zintegrowani z decyzjami, weto w brokerze, agent krytyczny
- [x] Etap 9 — universe 100+ krypto, akcje/ETF USA, jakość danych
- [ ] Etap 10 — infra: pyproject, Dockerfile, CI, migracje, backup/restore, health check
- [ ] Etap 11 — dashboard FastAPI + React/TS (fallback SPA)
- [ ] Etap 12 — testy ≥200, coverage, soak test 72h (start)
- [ ] Etap 13 — moduły analityczne (15 pozycji)
- [ ] Weryfikacja końcowa z GitHuba do pustego katalogu

## Log
### Etap 9 — ROZBUDOWA DANYCH / UNIVERSE (2026-12-21) ✅
- universe.py: top pary USDT z Binance wg wolumenu 24h (exchangeInfo +
  ticker/24hr; wykluczone stablecoiny bazowe i tokeny lewarowane) — live:
  >=100 par, BTC w top5. Lista zapisywana w risk_state ('universe:crypto').
- Historia z paginacją endTime (fetch_klines_paginated, >1000 świec naraz);
  interwały 1m–1w w mapie INTERVAL_SECONDS.
- Akcje/ETF/indeksy: EQUITY_TICKERS (SPY/QQQ/DIA/IWM/VTI + 22 pozycje
  portfela Karola) + makro Yahoo + ^TNX; refresh_equities live: >=25/34
  tickerów OK, SPY >200 świec dziennych (2y).
- Jakość danych: check_frame_quality (luki wg kroku interwału, duplikaty,
  spike'i >25%) + quality_check zapisujący do data_quality + quality_report.
  Braki są raportowane, NIE wypełniane sztucznymi danymi.
- Integracja: run_cycle odświeża universe+akcje co >=12h (osobny throttle,
  błędy izolowane try/except); rdzeń handlu nadal na 8 parach (stabilność),
  universe zasila cache/ML/analitykę.
- Dowód skali live (kopia bazy): refresh_universe = 100 symboli, 49 954
  świec zapisanych, 0 błędów; łącznie 106 symboli w cache; raport jakości
  dla 20 symboli: 1 z uwagami (luki/spike — zgodnie z rzeczywistymi danymi).
- TESTY: tests/test_stage9_universe.py — 8/8 (mocki + live).

### Etap 8 — AGENCI ZINTEGROWANI Z DECYZJAMI (2026-12-21) ✅
- agents.py przebudowany: głosy dla KAŻDEGO instrumentu (nie tylko BTC),
  zapisywane z decision_id i pełnym uzasadnieniem (dowody, ryzyka, warunki
  unieważnienia, cena odniesienia). Konsensus zwraca też meta z analizą
  konfliktów (dyspersja głosów; wysoki konflikt -> sygnał w signals).
- Agent krytyczny (Devil's Advocate, 13. głos): głosuje przeciw większości
  tylko przy realnych kontrargumentach (RSI skrajne, manipulacja, funding,
  odwrotne przepływy on-chain); inaczej ABSTAIN.
- Whale Tracker używa sygnału on-chain (Etap 6), ML Analyst — championa
  ml_engine z ABSTAIN (Etap 7).
- Weto Risk Managera EGZEKWOWANE w brokerze: run_cycle ustawia
  broker.set_veto_fn(agents.broker_veto_fn); stan weta per symbol w risk_state
  (ważność 2 h); odrzucone zlecenie ma powód w rekordzie orders (poprawka
  brokera: reject() zapisuje przyczynę).
- Ewaluacja OOS głosów (evaluate_votes, horyzont 4 h) uzupełnia correct;
  wagi agentów liczone z trafności po >=10 ocenionych głosach.
- Strategie HYB (use_agents) konsultują konsensus: SELL blokuje zakup,
  głosy linkowane do decision_id decyzji; benchmarki bez zmian (test).
- Dowód: cykl na kopii produkcji OK — po cyklu 208 głosów powiązanych
  z decyzjami, 16 głosów krytyka, whale_events rosną.
- TESTY: tests/test_stage8_agents.py — 9/9 (+ regresja Etapu 1: 14/14).

### Etap 7 — MACHINE LEARNING PRAWDZIWY (2026-12-21) ✅
- ml_engine.py: porównanie modeli (LogReg, RandomForest, GradientBoosting,
  Ensemble soft-voting; XGBoost/LightGBM/CatBoost: instalacja z PyPI
  zablokowana przez proxy środowiska — candidate_models() pomija je
  i raportuje faktycznych uczestników; kod gotowy na ich pojawienie się).
- Cel: zwrot NETTO po kosztach (etykieta: zwrot horyzontu 4h > koszt rundy
  0,3%). Cechy przyczynowe (12) — test leakage: zmiana przyszłości nie
  zmienia cech przeszłości. Walk-forward z embargo=H, kalibracja Platta,
  overfit gap (train vs OOS AUC), concept drift PSI per cecha, rejestr
  wersji w ml_models + artefakty pickle w data/models/.
- Champion/challenger: awans tylko przy przewadze PnL/trade nad championem
  (i >=10 transakcjach WF); rollback przy alercie dryfu championa.
  Predykcja z ABSTAIN przy |p-0.5|<0,08 albo braku modelu.
- Integracja: run_cycle trenuje przy nowych danych (throttle po czasie
  świec) i wstrzykuje context['ml_prediction']/['ml_p'] per symbol;
  strategie MLX konsumują championa (fallback legacy oznaczony).
- Live na kopii produkcji (3 488 próbek, 8 symboli): RF najlepszy
  (AUC OOS 0,527), ensemble 0,514; WSZYSTKIE modele ujemny PnL/trade
  po kosztach (-0,11% do -0,41%) — raportowane wprost; drift PSI wysoki
  dla ema50_dev/vol/atr = realna zmiana reżimu w próbce, nie błąd.
- TESTY: tests/test_stage7_ml.py — 11/11.

### Etap 6 — WHALE TRACKING PRAWDZIWY (2026-12-21) ✅
- whale.py: BTC (mempool.space -> fallback blockchain.info; mempool.space
  z tej VM timeoutuje, blockchain.info odpowiada), ETH przez publiczne RPC
  (publicnode/cloudflare/drpc — działają), logi Transfer USDT/USDC
  (stablecoin flows), Solana public RPC (getSlot OK; getBlock okresowo 429 —
  status raportowany uczciwie), statystyki Blockchair (kontekst sieci BTC).
- Klasyfikacja: transfer != zakup/sprzedaż; exchange_inflow/outflow tylko
  przy etykiecie giełdy z publicznych eksploratorów (mapa ETH_EXCHANGE_LABELS),
  inaczej large_transfer/'unknown'. Każdy sygnał: źródło, tx_id, czas zdarzenia
  i wykrycia (whale_events, UNIQUE dedup). Koncentracja stablecoinów -> signals.
- Integracja: run_cycle odświeża co >=1h i wstrzykuje context['whale_signal'];
  strategie WHL używają najpierw sygnału on-chain (fallback wolumenowy jawnie
  oznaczony 'volume_heuristic_fallback'). whale_signal_for_symbol: odpływ
  z giełd = akumulacja (BUY), napływ = presja podażowa (SELL), brak danych = None.
- Przebieg live 21.12: 50 zdarzeń znalezionych, 46 nowych w bazie (9 BTC
  z blockchain.info, 41 przepływów stablecoin >=$500k; 0 transferów ETH
  >=400 ETH w 3 blokach — próbka rzeczywista).
- TESTY: tests/test_stage6_whale.py — 9/9 (mocki + live smoke).

### Etap 5 — COPY TRADING PRAWDZIWY (2026-12-20) ✅
- copy_trading.py: Hyperliquid leaderboard (stats-data, 48 449 kont) z rankingiem
  (kapitał ≥100k, dodatni PnL allTime, score logarytmiczny: ROI+konsystencja
  okien+kapitał-kara za ujemne okna) — top 100 w tabeli investors; pozycje
  top kont przez api.hyperliquid.xyz/info clearinghouseState (retry na 429).
- SEC EDGAR na żywo działa: Form 4 (watchlista 10 spółek, tylko kody P/S)
  +27 prawdziwych transakcji insiderów; 13F-HR (Berkshire/Bridgewater/
  Renaissance/Citadel) +60 holdingów. Dwa błędy naprawione po teście live:
  prefiks xslF345X06/ w primaryDocument i losowe nazwy pliku tabeli 13F.
- House Stock Watcher: źródła publiczne zwracają 403/zamykają połączenie —
  status 'unavailable', zero generowanych danych (zgodnie z zasadą audytu).
- run_copy_cycle: papierowe kopiowanie LONG pozycji top5 do main_copy
  (skala = udział pozycji w koncie inwestora, cap 25% equity; zamknięcie
  przez inwestora = nasza sprzedaż; copy_events ze źródłem i ID inwestora).
  Przebieg live 20.12: top5 kont miało 0 otwartych pozycji -> 0 kopii
  (uczciwy wynik; mechanizm dowodzi test mockowany: otwarcie+zamknięcie).
- strategies CPY: najpierw prawdziwy copy_signal (kierunek netto publicznych
  pozycji HL), fallback wewnętrzny jawnie oznaczony 'internal_fallback'.
- TESTY: tests/test_stage5_copy.py — 7/7 (w tym live leaderboard+pozycje).

### Etap 4 — OCHRONA ZYSKÓW (2026-12-20) ✅
- protection.py przebudowany: wszystkie warianty A–H jako równoległe trackery
  utrwalone w protection_state (tylko aktywny C wykonuje wyjścia; reszta to
  shadow-triggery do porównania). Stan nie jest już tylko w pamięci procesu.
- Mechanizmy pozycyjne (position_protections, wołane w cyklu portfeli):
  dynamiczny stop ATR (floor trailing stopu), break-even z prowizjami,
  częściowa realizacja zysku (50% po +15%, jednorazowo), flash-crash
  (spadek ≥7% -> wyjście + cooldown). Tabela position_protection (migracja 5).
- Limity portfela (risk_limits_check): dzienna strata 5% / tygodniowa 10%
  blokują zakupy, 2x limit = close_all; korelacja ekspozycji > 0,90 blokuje
  zakupy. Cooldown re-entry (tabela cooldowns) egzekwowany w portfolios.py
  po zamknięciu pozycji i po flash-crash.
- Backtest porównawczy na NIEZALEŻNYCH danych (dzienne Binance, 1095 świec,
  BTC+ETH): BTC — najlepszy B (60%): +95,4% przy DD 27,9% (buy&hold -21,1%);
  ETH — wszystkie ujemne, najmniej E (90%): -13,3% (buy&hold -51,5%).
  Brak z góry zakładanego zwycięzcy; pełne wyniki: reports/protection_backtest.md.
- TESTY: tests/test_stage4_protection.py — 11/11. Cykl na kopii produkcji:
  audit OK, 96 wierszy protection_state (12 portfeli x 8 wariantów),
  90 wierszy position_protection.

### Etap 3 — STREAMING 24/7 (2026-12-20) ✅
- ws_stream.py przebudowany na usługę ciągłą: reconnect z backoffem, heartbeat
  (ping + znacznik ostatniej wiadomości), BookSync (snapshot+delty, wykrywanie
  luk U/u, resync), walidacja danych, fallback REST po 5 nieudanych próbach WS
  z próbą powrotu co 5 min, watchdog wymuszający reconnect przy zastoju,
  monitoring opóźnień, plik heartbeat logs/stream_heartbeat.json, osobne
  interwały ochrony (10 s) i analizy (300 s), obsługa sygnałów, plik PID.
- run_stream.py: wiring ochrony (trailing stopy + Capital Protection co 10 s
  na cenach strumienia, niezależnie od cyklu godzinnego). stream.sh
  (start/stop/status), deploy/karol-quant-stream.service (unit gotowy;
  w tej VM brak user bus — realny start: stream.sh + cron @reboot).
- TESTY: tests/test_stage3_stream.py — 8/8. Smoke na żywo (25 s): WS odrzucony
  (Binance geo/proxy — komunikat 'restricted location'), usługa przeszła
  w tryb REST: 12 wiadomości, prawdziwe ceny BTC/ETH, latency ~286 ms,
  heartbeat mode='rest' — raportowane uczciwie.

### Etap 2 — SILNIK ORDER BOOK (2026-12-20) ✅
- execution_engine.py: fetch_book dla Binance/Kraken/Coinbase (publiczne API,
  zweryfikowane na żywo dla 3 giełd), plan_fills chodzi po poziomach książki
  (kupno po asks, sprzedaż po bids), VWAP, realny spread, poślizg względem
  best bid/ask, partiale z głębokości (nie równe chunki), status
  FILLED/PARTIAL/REJECTED + unfilled_qty, min. zlecenia per giełda, prowizje
  per giełda (Kraken 0,4%, Binance 0,1%, Coinbase 0,6%), model opóźnień.
- broker.py: execute(..., book=...) używa silnika (execution_model='orderbook'
  w orders + wpis 'execution' w audit_log z VWAP/spread/latency); przy braku
  książki fallback legacy jawnie oznaczony 'legacy'. SELL bez qty rozwiązuje
  ilość z pozycji przed planowaniem; BUY przycinany do dostępnej gotówki.
- run_cycle.py pobiera książkę Binance (limit 50) per symbol do kontekstu;
  portfolios.py przekazuje book do wykonań.
- TESTY: tests/test_stage2_execution.py — 12/12 (w tym live book z 3 giełd).
  Cykl na kopii produkcji: audit OK. (W tym przebiegu cyklu brak sygnałów
  handlowych, więc brak nowych zleceń — ścieżka orderbook dowiedziona testami
  integracyjnymi brokera.)

### Etap 1 — KSIĘGOWOŚĆ (2026-12-20) ✅
- money.py: Decimal, kwantyzacja 1e-8, polityka precyzji udokumentowana.
- db.py: migracje addytywne (tabele orders, fills, valuations, protection_state,
  cooldowns, risk_state, investors, investor_trades, copy_events, whale_events,
  ml_models, lessons, data_quality; kolumny trades.order_id/fill_id,
  agent_votes.decision_id/justification); connect(path, busy_timeout, autocommit).
  Backup bazy produkcyjnej przed migracją: data/quant_backup_pre_audit_20261220.db.
- broker.py: idempotencja (idempotency_key z decision_id, UNIQUE, BEGIN IMMEDIATE,
  atomowe zamówienie+fille+pozycja+gotówka, retry zwraca te same fille),
  order_id/fill_id per chunk, Decimal wszędzie, equity() bez fallbacku avg_price
  (complete/missing/stale/as_of + tabela valuations + ostrzeżenie w audit_log),
  budżet z prowizją (INCLUDE_FEE_IN_BUDGET), hook weta Risk Managera w brokerze.
- auditor.py: reconcile() w Decimal + wykrywanie duplikatów po decision_id/order_id,
  prowizje walidowane wobec znanych stawek (legacy + giełdy), brak ceny = warning.
- Wywołujący zaktualizowani: portfolios.py (blokada decyzji przy niekompletnej
  wycenie i braku ceny symbolu), run_cycle.py, report.py, dashboard.py.
- TESTY: tests/test_stage1_accounting.py — 14/14 zaliczonych, w tym obowiązkowy
  test 100 równoległych prób tego samego zlecenia = 1 zakup, 1 obciążenie.
- Weryfikacja na kopii bazy produkcyjnej: cykl działa, reconcile 112/112 OK.
