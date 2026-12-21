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
