# KAROL QUANT AI — autonomiczny system PAPER TRADING

Kapitał wyłącznie symulacyjny. Zero prawdziwych pieniędzy, zero prawdziwych zleceń.

## Szybki start
```bash
cd ~/workspace/karol-quant-ai
python3 run_cycle.py            # jeden pełny cykl: dane -> analizy -> decyzje -> audyt
python3 run_daily_report.py     # raport dzienny (rozdz. 38) -> reports/
python3 dashboard.py            # dashboard.html
python3 tests/run_final_test.py # test końcowy (rozdz. 39) — na czystej bazie daje 26/26
python3 ws_stream.py            # próba strumienia WebSocket (w tym środowisku proxy blokuje wss)
```

## Harmonogram (aktywny, poza kodem)
- `run_cycle.py` — co godzinę (audytor działa w każdym cyklu).
- `run_daily_report.py` — codziennie 19:00 America/Chicago.
- `run_evolution.py` — ranking ewolucji raz w tygodniu, niedziela ok. 18:00 America/Chicago.

## Moduły
| Plik | Rola |
|---|---|
| config.py / db.py | konfiguracja; schemat SQLite (portfele, pozycje, transakcje, decyzje z Decision ID, świece, sygnały, eksperymenty, audyt) |
| market_data.py | współdzielony Market Data Engine: Binance REST + Yahoo + CoinGecko, cache SQLite, fallback źródła |
| ws_stream.py | kanał WebSocket Binance (gotowy; w tym środowisku wss blokowane przez proxy) |
| indicators.py | EMA/RSI/MACD/Bollinger/ATR/Donchian + regresja logistyczna numpy |
| broker.py | Paper Broker: prowizja 0,1%, poślizg, partial fills, trailing stop |
| portfolios.py | 12 portfeli głównych + silnik decyzji portfela |
| strategies.py | AI QUANT LAB: 100 wariantów, 10 rodzin, sygnały |
| protection.py | Capital Protection A–H (rozdz. 25) |
| counterfactual.py | scenariusze alternatywne + klasyfikacja błędów (rozdz. 26) |
| analytics.py | Opportunity (27), Manipulation (28), Global Intel (29), Crash Risk (31) |
| news_engine.py | RSS + sentyment + pomiar reakcji rynku (rozdz. 30) |
| allocation.py | 7 metod alokacji kapitału (rozdz. 32) |
| agents.py | 12 agentów decyzyjnych z wetem Risk Managera (rozdz. 33) |
| auditor.py | audytor spójności + protokół incydentu + diagnostyka/backup (rozdz. 34–35) |
| evolution.py | ranking ewolucji, deflated Sharpe, nowe wersje, readiness LEVEL 0–5 (rozdz. 24, 37) |
| memory_hist.py | pamięć historyczna i podobne sytuacje (rozdz. 36) |
| backtest.py | backtest + walk-forward na świecach historycznych |
| report.py / run_daily_report.py | raport dzienny 20 punktów (rozdz. 38) |
| dashboard.py | statyczny dashboard HTML (mobile-friendly) |
| run_cycle.py | runner pełnego cyklu, stan w SQLite (odporny na restart) |

## Dokumenty
- `STATUS.md` — postęp budowy.
- `REQUIREMENTS.md` — macierz wymagań rozdz. 23–40 ze statusami i dowodami.
- `TEST_RESULTS.md` — rzeczywiste wyniki testu końcowego (26/26) i ograniczenia.
- `data/quant.db` — baza SQLite (stan systemu); `data/quant_backup.db` — backup z diagnostyki.
