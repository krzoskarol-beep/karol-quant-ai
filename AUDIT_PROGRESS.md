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
- [x] Etap 10 — infra: pyproject, Dockerfile, CI, migracje, backup/restore, health check
- [x] Etap 11 — dashboard FastAPI + React/TS (fallback SPA)
- [x] Etap 12 — testy ≥200, coverage, soak test 72h (start)
- [x] Etap 13 — moduły analityczne (15 pozycji)
- [ ] Weryfikacja końcowa z GitHuba do pustego katalogu

## PUSH CZEKAJĄCY (2026-12-21)
- Etapy 10, 11 i 12: pushe na audit-fixes NIEUDANE. Próby przy etapie 10
  i 11: GitHub API 403 "Resource not accessible by integration" przy
  tworzeniu tree (aplikacja GitHub nie ma obecnie dostępu do zapisu w repo;
  etapy 6–9 przechodziły wcześniej). Próba przy etapie 12: przekroczony
  limit oczekiwania (timeout 500 s) — po sprawdzeniu HEAD zdalny bez zmian
  (f1cfcea2, Etap 9). Zgodnie z instrukcją program NIE jest zatrzymany:
  praca trwa lokalnie, pushe zostaną ponowione na końcu (etap 13 /
  weryfikacja końcowa); do wypchnięcia lokalnie: etapy 10+11+12(+13).

## Log
### WERYFIKACJA KOŃCOWA (2026-12-21) ✅ z zastrzeżeniami — FINAL_VERIFICATION.md
- Czysta kopia drzewa w ~/workspace/karol-quant-ai-verify/ (metoda
  równoważna — gałąź zdalna nie zawiera etapów 10–13 przez blokadę pushy):
  świeży venv + instalacja z requirements.txt OK; pełna suita testów
  w kopii zielona (exit 0); czysta baza: 112 portfeli, migracje OK.
- ZASTRZEŻENIE: pełny cykl na ZIMNEJ bazie nie zmieścił się w 900 s w tej
  VM (wąskie gardło: pętla labu na długich historiach + zimny universe);
  na ciepłej kopii produkcji cykl kończy się w ~82 s. Szczegóły i liczby
  w FINAL_VERIFICATION.md.
- Soak test 72 h: W TRAKCIE (start 2026-12-21T07:44:11Z; po 8 iteracjach
  0 błędów, proces żyje).

### Etap 13 — ANALYTICS PLUS (2026-12-21) ✅
- analytics_plus.py — wszystkie 15 ulepszeń, liczone wyłącznie z bazy:
  (1) zmiany trendu (EMA9/21), (2) utracone okazje (HOLD -> ruch >5%/24h),
  (3) przedwczesne sprzedaże, (4) fałszywe wybicia BRK, (5) wpływ newsów
  (decyzje NWS/news vs ruch po decyzji), (6) ranking sektorów (mapa 33
  symboli), (7) przepływy kapitału netto z transakcji, (8) sezonowość
  (godzina/dzień tygodnia), (9) benchmarki BTC/ETH/S&P 500 (SPY 1d),
  (10) pogorszenie strategii (okno wczesne vs późne), (11) Monte Carlo
  (bootstrap wycen, p5/p50/p95, prob. straty), (12) stress testy
  -10/-20/-30%, (13) raport tygodniowy (markdown do reports/),
  (14) koszty decyzji (prowizje+poślizg per portfel), (15) rejestr lekcji
  (zapisy do tabeli lessons z analiz 2–4).
- Dowód live na kopii produkcji: run_all OK — sektory z prawdziwych świec
  universe (Storage +9,84%), news impact z 348 decyzji HOLD (śr. +0,46%),
  raport tygodniowy: 116 transakcji; missed/premature/false_breakouts = 0
  (progi nieosiągnięte w krótkiej historii — uczciwe zera, nie wymysły);
  Monte Carlo main_core: insufficient_data (<10 pełnych wycen) — raportowane
  wprost.
- TESTY: tests/test_stage13_analytics.py — 11/11 na zaseedowanych danych
  o znanych własnościach.

### Etap 12 — TESTY ROZSZERZONE + SOAK (2026-12-21) ✅ (soak W TRAKCIE)
- tests/test_stage12_scenarios.py (17): wszystkie scenariusze obowiązkowe
  audytu — podwójne wykonanie (idempotencja), równoległość 8 portfeli
  (osobne połączenia), brak ceny, zerowa płynność, partial fill z cienkiego
  booka, zerwanie WS -> fallback REST, restart z odtworzeniem stanu,
  awaria bazy na kopii (wykryta), brak sieci (mock), flash crash -30%
  (wyjście + cooldown), trailing stop brokera, błędne sygnały (puste/NaN/
  1-wierszowe df), prowizje (matematyka), integralność historii po
  podwójnym zapisie, izolacja 112 portfeli, sprzedaż bez pozycji.
- tests/test_stage12_parametrized.py (115 przypadków): Decimal HALF_UP,
  wskaźniki (SMA/RSI/Bollinger/ATR), 10 strategii x 4 scenariusze,
  odrzucenia brokera, progi ochrony A–H, cooldowny, matematyka luk jakości.
- tests/test_stage12_soak_smoke.py (2): iteracja soak (też z flash crashem)
  przechodzi niezmienniki.
- ŁĄCZNIE: 240 testów zebranych (pytest --collect-only), cała suita zielona.
- COVERAGE modułów krytycznych: 93% łącznie (db 100%, protection 96%,
  money 94%, execution_engine 92%, broker 91%) — cel 90% osiągnięty.
- SOAK TEST 72 h: URUCHOMIONY 2026-12-21T07:44:11Z (PID 18613,
  data/soak_test.db — baza odizolowana, NIE produkcyjna; interwał 300 s;
  status: data/soak_status.json, log: logs/soak_test.log). Pierwsza
  iteracja OK (audyt 112 portfeli czysty). Status: W TRAKCIE — wynik
  końcowy po 72 h, poza horyzontem tego programu naprawczego.

### Etap 11 — DASHBOARD (2026-12-21) ✅
- api.py (FastAPI): /api/summary, /api/portfolios (+detal), /api/positions,
  /api/trades, /api/ranking (112), /api/investors, /api/signals, /api/risk,
  /api/decisions, /api/ml, /api/services (świeżość usług + diagnostyka),
  /api/equity-curve, /api/export/{trades,portfolios,decisions,signals}
  (CSV/JSON), POST /api/emergency-stop i /api/emergency-resume
  (risk_state global_stop — ten sam mechanizm, który czyta run_cycle),
  /health. Autoryzacja X-API-Token, gdy ustawiony QUANT_API_TOKEN.
- Frontend React+TypeScript (Vite) w frontend/: buduje się w VM
  (npm install + tsc + vite build OK, dist ~153 KB JS). Zakładki: Portfele,
  Ranking, Pozycje, Transakcje, ML, Copy, Ryzyko (z EMERGENCY STOP),
  Usługi; wykres krzywej kapitału (SVG), dark/light mode, responsywny,
  token API w localStorage, auto-odświeżanie 60 s. Serwowany przez FastAPI
  z frontend/dist (stary dashboard.html zastąpiony).
- Dowód live: serwer na kopii produkcji — /api/summary: 112 portfeli,
  116 transakcji, 90 otwartych pozycji; / zwraca zbudowaną aplikację.
- TESTY: tests/test_stage11_api.py — 9/9 (TestClient, baza odizolowana;
  wymaga httpx2 — dopisany do requirements).

### Etap 10 — INFRASTRUKTURA PRODUKCYJNA (2026-12-21) ✅ (lokalnie; push czeka)
- pyproject.toml (metadane, zależności, pytest/coverage) + requirements.txt
  z wersjami zablokowanymi z pip freeze działającego .venv.
- Dockerfile (python:3.12-slim, HEALTHCHECK) + docker-compose.yml
  (usługi cycle/api/stream, wolumen danych) + .env.example + GitHub Actions
  CI (.github/workflows/ci.yml: instalacja, py_compile, pytest, coverage).
  UWAGA UCZCIWIE: Docker jest NIEDOSTĘPNY w tej VM — pliki zweryfikowane
  STATYCZNIE (parsowanie YAML/TOML w testach, składnia Dockerfile);
  build obrazu wymaga hosta z Dockerem.
- Migracje: wersjonowane (db.MIGRATIONS + schema_migrations), CLI
  migrate.py (status/apply z automatycznym backupem przed migracją);
  test upgrade starej bazy zachowuje dane.
- Backup/restore: auditor.make_backup/restore_backup/verify_restore
  (SQLite backup API + PRAGMA integrity_check + porównanie liczników);
  test pełnego cyklu backup->restore->weryfikacja przechodzi.
- Monitoring: diagnostics rozszerzone o CPU% i RAM systemu (psutil);
  healthcheck.py (baza, tabele, świeżość audytu, dysk; exit code);
  logconfig.py — logowanie z rotacją (logs/quant.log 5MBx5), podpięte
  w run_cycle.
- TESTY: tests/test_stage10_infra.py — 8/8.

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

## Push etapów 10–13 — BLOKADA (2026-12-21 02:29 CST)
- Etapy 6–9 wypchnięte (HEAD audit-fixes = f1cfcea2). Etapy 10–13 ukończone LOKALNIE, kompletne drzewo = 88 plików.
- Push zwraca 403 „Resource not accessible by integration" przy tworzeniu tree — aplikacja GitHub Muse utraciła uprawnienie zapisu (Contents) do repo; odczyt działa. Potwierdzone ponowną próbą głównego agenta 21.12 02:29 CST.
- Po przywróceniu uprawnień: jeden push manifestu stanu końcowego (message: „Etapy 10-13: ...") + dopisanie wpisu do rekordu sync. Manifest buduje się jak w poprzednich etapach (pliki tekstowe, bez data/*.db, __pycache__, .venv, node_modules, dist).
- Soak test 72 h: start 2026-12-21T07:44:11Z, PID 18613, data/soak_test.db, status data/soak_status.json — w trakcie.
