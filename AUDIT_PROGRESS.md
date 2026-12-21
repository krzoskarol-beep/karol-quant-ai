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
- [ ] Etap 2 — silnik order book (execution_engine.py)
- [ ] Etap 3 — streaming 24/7 (ws_stream.py przebudowa)
- [ ] Etap 4 — ochrona zysków A–H równolegle + nowe mechanizmy + backtest wariantów
- [ ] Etap 5 — copy trading (Hyperliquid, EDGAR 13F/Form 4)
- [ ] Etap 6 — whale tracking (mempool.space, ETH RPC, stablecoin flows)
- [ ] Etap 7 — ML: sklearn (+xgb/lgbm/catboost jeśli instalowalne), champion/challenger
- [ ] Etap 8 — agenci zintegrowani z decyzjami, weto w brokerze, agent krytyczny
- [ ] Etap 9 — universe 100+ krypto, akcje/ETF USA, jakość danych
- [ ] Etap 10 — infra: pyproject, Dockerfile, CI, migracje, backup/restore, health check
- [ ] Etap 11 — dashboard FastAPI + React/TS (fallback SPA)
- [ ] Etap 12 — testy ≥200, coverage, soak test 72h (start)
- [ ] Etap 13 — moduły analityczne (15 pozycji)
- [ ] Weryfikacja końcowa z GitHuba do pustego katalogu

## Log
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
