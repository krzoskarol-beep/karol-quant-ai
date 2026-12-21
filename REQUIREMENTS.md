# KAROL QUANT AI — MACIERZ WYMAGAŃ

Status: ✅ = zaimplementowane + dowód w teście; 🟡 = zaimplementowane, weryfikacja długoterminowa w toku; ❌ = niezrealizowane (z przyczyną).
Dowody: `TEST_RESULTS.md`, `logs/final_test_output.txt`, `logs/cycle_output.json`.

| Rozdz. | Funkcja | Status | Kod | Test / dowód | Ograniczenia |
|---|---|---|---|---|---|
| 1–22 | Rdzeń paper trading: broker, prowizje, poślizg, partial fills, trailing stop | ✅ | broker.py, portfolios.py | Test końcowy pkt 7–12 | Poślizg modelowany formułowo, nie z realnego order booku per trade |
| 1–22 | 12 portfeli głównych z własnym kapitałem i ryzykiem | ✅ | portfolios.py | Pkt 4 | — |
| 23 | AI QUANT LAB: 100 wariantów / 10 rodzin × 10, po 6 000 USD | ✅ | strategies.py | Pkt 5–6 | Rodziny CPY kopiują rodziny, nie zewnętrznych traderów (brak darmowego legalnego źródła) |
| 23 | Współdzielony Market Data Engine (1 pobranie/instrument) | ✅ | market_data.py | Pkt 1–2; cykl: 57 pobrań na cały system | REST polling zamiast WS (patrz 39) |
| 24 | Ewolucja: ranking wagowy, normalizacja, deflated Sharpe, min. próba, split 20/30/30/20 | ✅/🟡 | evolution.py | Pkt 19 | Cykle tygodniowe wymagają czasu; spawn nowych wersji zaimplementowany (spawn_new_version), nieuruchomiony jeszcze w produkcji |
| 24 | Nowe wersje = nowe ID, log zmian parametrów | ✅ | evolution.py (param_changes) | Kod + tabela w DB | Pierwsza ewolucja po tygodniu danych |
| 25 | Capital Protection A–H, wzór peak/protected/threshold, próg nieodwracalny | ✅ | protection.py | Cykl produkcyjny (brak triggera przy bieżących zyskach — poprawne) | Wariant H zależy od crash score; F/G od ATR/zmienności z kontekstu |
| 26 | Counterfactual Engine: scenariusze + horyzonty 5m–30d, klasyfikacja błędów | ✅/🟡 | counterfactual.py | 380 zadań oczekujących po cyklu | Oceny dojrzewają do 30 dni — pełna klasyfikacja błędów po czasie |
| 27 | Early Opportunity Detector 0–100 ze składnikami | ✅ | analytics.py | Pkt 15 | Social sentiment ograniczony do RSS (brak darmowego API social); nowe listingi: exchangeInfo dostępne, flaga w score |
| 28 | Detektor manipulacji 0–100, anomalia ≠ dowód | ✅ | analytics.py | Pkt 16 | Heurystyki na świecach/depth; brak danych tickowych do pełnego spoofingu |
| 29 | Global Market Intelligence: korelacje z lagami, rotacja, stablecoiny, reżim | ✅ | analytics.py | Cykl: reżim risk-on, korelacje zapisane w signals | CoinGecko free ma limity zapytań |
| 30 | News & Political Impact: RSS, sentyment, reakcje 1h–7d | ✅/🟡 | news_engine.py | 90 wiadomości w cyklu | Pomiar reakcji dojrzewa (zadania w experiments); Reuters RSS niedostępny za darmo — użyto Fed/SEC/CoinDesk/Cointelegraph |
| 31 | Crash Risk Engine 0–100 + pasma + reakcje portfela + rejestr alarmów | ✅ | analytics.py | Pkt 14; cykl 26,7 | Rejestr fałszywych alarmów = sygnały w DB; ocena trafności po czasie |
| 32 | Alokacja: EW/RP/InvVol/MinVar/HRP/Kelly/signal-quality, koszt realokacji | ✅ | allocation.py (scipy SLSQP dla RP/MinVar) | logs/allocation_check.txt: wszystkie 7 metod, wagi+gotówka=1,0; wkłady ryzyka RP = 0,25/aktywo | Kelly przy słabych zwrotach słusznie daje 100% gotówki |
| 33 | 12 agentów, BUY/SELL/HOLD/ABSTAIN, weto Risk Managera, wagi OOS | ✅ | agents.py | Cykl: 12 głosów, konsensus BTC HOLD | Wagi OOS = równe do czasu zebrania ≥10 ocenionych głosów |
| 34 | Audytor: rekonstrukcja z dziennika, protokół incydentu, brak nadpisywania historii | ✅ | auditor.py | Pkt 22 (112/112 OK) | Protokół incydentu przetestowany pośrednio w pierwszym przebiegu (fałszywy alarm duplikatów — naprawiony) |
| 35 | Diagnostyka i naprawa: reconnect, fallback źródła, backup, zasoby | ✅ | auditor.diagnostics, market_data (fallback CoinGecko) | Pkt 23 | Restart usług = ponowny run_cycle (brak demona); zmiany formatu API wykrywane przez błędy parsowania w logach |
| 36 | Pamięć historyczna: Decision ID, podobne sytuacje ze statystyką | ✅ | memory_hist.py, db.py | Pkt 21 | Indeks sytuacji budowany z bieżących świec (500 × 8 symboli) |
| 37 | Readiness LEVEL 0–5 z kryteriami | ✅/🟡 | evolution.readiness_level | Pkt 20 (L1 na starcie) | L5 wymaga ≥90 dni forward — w toku z definicji |
| 38 | Raport dzienny 20 punktów z rzeczywistych danych | ✅ | report.py, run_daily_report.py | Pkt 24 + raport z cyklu | Harmonogram 19:00 America/Chicago aktywny (cron poza kodem) |
| 39 | Test końcowy od zera z dowodami | ✅ (26/26) | tests/run_final_test.py | TEST_RESULTS.md | WebSocket: ❌ w tym środowisku (proxy blokuje wss) — REST polling działa; dowód próby w TEST_RESULTS.md |
| 40 | Realizacja całości, macierz, uczciwe statusy | ✅ | ten plik + STATUS.md | — | 100% tylko tam, gdzie są dowody powyżej |

## AUDYT — etapy napraw (gałąź audit-fixes)
| Etap | Zakres | Status | Dowód |
|---|---|---|---|
| A1 | Idempotencja wykonań (order_id, idempotency_key, atomowe transakcje, test 100 równoległych prób) | ✅ | tests/test_stage1_accounting.py (14/14) |
| A1 | equity() bez fallbacku avg_price: wycena niekompletna/stale/ostrzeżenie/blokada decyzji | ✅ | testy + tabela valuations |
| A1 | Decimal w księgowości (money.py) + reconcile z pełnej historii (Decimal) | ✅ | reconcile 112/112 na kopii produkcji |
| A1 | Budżet zakupu obejmuje prowizję (INCLUDE_FEE_IN_BUDGET) | ✅ | test_budget_includes_fee |
| A2 | Silnik order book: asks/bids, głębokość, VWAP, spread, partiale z książki, prowizje per giełda (Kraken 0,4%), min. zlecenia, niewykonane zlecenia | ✅ | tests/test_stage2_execution.py (12/12, w tym live z 3 giełd) |
| A3 | Streaming 24/7: reconnect/backoff, heartbeat, sync książki z wykrywaniem luk, fallback REST, watchdog, osobne interwały ochrony/analizy | ✅ (tryb REST w tej VM — WS blokuje geo/proxy Binance) | tests/test_stage3_stream.py (8/8) + smoke 25 s na żywo |
| A4 | Ochrona: warianty A–H równolegle (trackery w DB), trailing pozycji/portfela, stop ATR, break-even z prowizją, partial TP, flash-crash, limity dzienny/tygodniowy, limit korelacji, cooldown re-entry; backtest porównawczy 50–90% na danych niezależnych | ✅ | tests/test_stage4_protection.py (11/11); reports/protection_backtest.md |
| A5 | Copy trading prawdziwy: Hyperliquid leaderboard+pozycje, EDGAR Form 4/13F, ranking inwestorów, kopiowanie papierowe do main_copy ze źródłem+ID; House Watcher niedostępny = status, nie dane | ✅ | tests/test_stage5_copy.py (7/7, w tym live); przebieg live: HL 100 kont, EDGAR +27 Form 4, +60 holdingów 13F |
| A6 | Whale tracking prawdziwy: BTC (mempool.space/blockchain.info), ETH RPC, stablecoin flows USDT/USDC, Solana RPC, Blockchair; transfer != trade; inflow/outflow tylko z etykietami giełd; sygnał on-chain dla strategii WHL | ✅ (Solana: publiczne RPC okresowo 429 — status uczciwy) | tests/test_stage6_whale.py (9/9, w tym live); przebieg live: 46 nowych zdarzeń |
| A7 | ML prawdziwy: porównanie modeli (sklearn: logreg/RF/GBM + ensemble; xgb/lgbm/catboost zablokowane przez proxy PyPI — kod warunkowy), cel netto po kosztach, leakage control, walk-forward+embargo, kalibracja, overfitting gap, drift PSI, champion/challenger+rollback, ABSTAIN | ✅ (uczciwie: bieżące modele mają ujemny WF PnL po kosztach) | tests/test_stage7_ml.py (11/11); trening live na kopii produkcji: 3 488 próbek, champion RF AUC 0,527 |
| A8 | Agenci zintegrowani: głosy per instrument z decision_id+uzasadnieniem, agent krytyczny, analiza konfliktów, weto Risk Managera egzekwowane w brokerze (risk_state), ewaluacja OOS głosów i dynamiczne wagi, bramka HYB, benchmarki niezależne | ✅ | tests/test_stage8_agents.py (9/9); cykl na kopii produkcji: 208 głosów powiązanych z decyzjami |
| A9 | Universe: min. 100 płynnych par USDT (ranking wolumenu), akcje/ETF/indeksy USA z Yahoo (ETF + 22 pozycje Karola + ^TNX), paginacja historii, interwały 1m–1w, system jakości danych (luki/duplikaty/spike'i -> data_quality) | ✅ | tests/test_stage9_universe.py (8/8, w tym live: top100 i refresh akcji) |
| A10 | Infra: pyproject + requirements z blokadą wersji, Dockerfile/compose (weryfikacja statyczna — brak Dockera w VM), CI GitHub Actions, migracje wersjonowane z backupem, backup+zweryfikowany restore, monitoring CPU/RAM, health check, logi z rotacją | ✅ | tests/test_stage10_infra.py (8/8) |
| A11 | Dashboard: FastAPI (portfele/pozycje/transakcje/ranking 112/inwestorzy/sygnały/ryzyko/decyzje/ML/usługi/eksport/emergency stop, auth tokenem) + frontend React+TypeScript (dark mode, mobile, wykres kapitału) | ✅ | tests/test_stage11_api.py (9/9); build Vite OK; live na kopii produkcji: 112 portfeli |
| A12 | Testy ≥200 przypadków ze scenariuszami obowiązkowymi audytu, coverage ≥90% modułów krytycznych, soak test 72 h uruchomiony | ✅ | 240 testów, suita zielona; coverage krytycznych 93%; soak W TRAKCIE od 2026-12-21T07:44:11Z (data/soak_status.json) |
| A13 | Analytics Plus: 15 ulepszeń (trend, okazje, sprzedaże, wybicia, newsy, sektory, przepływy, sezonowość, benchmarki, pogorszenie, Monte Carlo, stress, raport tygodniowy, koszty decyzji, lekcje) | ✅ | tests/test_stage13_analytics.py (11/11); run_all live na kopii produkcji OK |

## W trakcie weryfikacji długoterminowej
- Forward testing do LEVEL 5 (min. 90 dni) — wszystkie strategie startują z L0/L1.
- Tygodniowe cykle ewolucji (pierwszy ranking produkcyjny po zebraniu ≥ MIN_TRADES przez większość labu).
- Dojrzewanie eksperymentów counterfactual (do 30 dni) i pomiarów wpływu newsów (do 7 dni).
- Ocena trafności Crash Risk (fałszywe alarmy vs rzeczywiste załamania).
