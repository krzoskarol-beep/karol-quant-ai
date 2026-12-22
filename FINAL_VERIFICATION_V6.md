# FINAL VERIFICATION V6 — KAROL QUANT AI (2026-12-22)

Weryfikacja wersji po AUDIT V6 (gałąź audit-fixes). Paper trading only.

## Publikacja

| Element | Wynik |
|---|---|
| Publikacja V5 (krok 0) | TAK — commity `c255e7a` + `12680dc` (podział wymuszony limitem HTTP 413 konektora), dokument FV5: `46a0508`; bez scalania z main |
| CI dla V5 | run #73 (kod v5) **success**; run #74 (sam plik danych) failure — flaky, nieodtwarzalny lokalnie; run #75 **success** |
| Publikacja V6 | TAK — jeden commit `0f29ab462cadb2e14c5ec258e700bd13d0370ec8` (26 plików), karta zgody zatwierdzona |
| Zdalny HEAD po V6 | **`0f29ab462cadb2e14c5ec258e700bd13d0370ec8`** (potwierdzony odczytem list_branches) |
| CI dla V6 | run #76 (0f29ab4) — **success** |

## Warunki odbioru v6

| Warunek | Status |
|---|---|
| V6-1 Cash/Defensive — prawdziwa strategia DEF, twardy limit 70/30 | TAK — osobna logika (bramka zmienności, RSI≤28 + cena>EMA200, wyjście RSI≥55/średnia/72h); limit egzekwowany w sizingu i przycinaniu; symulacja maks. ekspozycja 18,82% (wymuszona 26,99%); test_auditv6_defensive 10/10 (przed: 10 failed) |
| V6-2 rozdzielone decyzje / zlecenia / częściowe wykonania / zamknięte transakcje | TAK — report.activity_counts + zamknięcia FIFO ledger.full_close_events; ten sam błąd naprawiony w evolution.compute_stats; test_auditv6_reporting 14/14 (przed: 14 failed) |
| V6-3 precyzja giełdy, koniec dust-filli | TAK — precision.py (step/tick/min_notional), bramki przed wykonaniem we wszystkich ścieżkach; test_auditv6_precision 49/49 (przed: dust 8E-8 ADA wykonywany) |
| V6-4 wycena: brak ceny blokuje publikację wyniku zbiorczego | TAK — broker equity=None przy niekompletnej wycenie; raport: „WYNIK ZBIORCZY NIEKOMPLETNY"; test_auditv6_valuation 6/6 + regresja raportu (przed: fikcyjna strata 17 343,75 USD) |
| V6-5 raport dzienny rozbudowany | TAK — sekcje 21–26: PnL 24h/7d/30d ze snapshotów, ROI, gotówka, ekspozycja ważona kapitałem, benchmarki, Sharpe/Sortino/PF, ranking wszystkich 112 portfeli |
| V6-6 weryfikacja rentowności (MC/bootstrap/koszty/przeuczenie/nowe dane) | TAK — verify_edge_v6.py, wyniki w results/audit_v6/; werdykt negatywny (patrz niżej) |
| V6-7 ablacja z wynikami negatywnymi | TAK — ablation_v6.json; limit ekspozycji jedyny jednoznacznie pomocny element |
| Pełna regresja (drzewo zintegrowane) | TAK — **552/552 passed, 0 failed** (466 v5 + 86 nowych v6), komenda CI `pytest tests/ -q`, exit 0 |
| Zestaw legacy | TAK — **39/39 passed** (stage1+stage2+p0_broker+p1_execution_mode, QUANT_EXECUTION_MODE=legacy) |
| Bramka promocji ML | BEZ ZMIAN; żaden model jej nie spełnia — wszystkie observation |
| Soak 24 h v6 | URUCHOMIONY na finalnym kodzie zintegrowanym (worktree kq-v6-soak @ 071e275, tryb legacy); iteracja 1: ok=true, 0 failures, niezmienniki zielone. Soaki v3/v4/v5 po restarcie VM: wszystkie doszły do iteracji 20, 0 failures, niezmienniki OK (ostatni zapis; procesy nieaktywne w chwili raportu po kolejnym restarcie środowiska) |
| Docker | CZĘŚCIOWO — brak Dockera w VM; build obrazu niezweryfikowany uruchomieniowo (jak v3–v5) |
| Cleanroom v6 | OTWARTY PUNKT FORMALNY — ta sama systemowa kontrola ryzyka wykonania co przy cleanroomach v4/v5; nie obchodzono. Odpowiednik: pełna regresja na drzewie zintegrowanym + CI success |

## Weryfikacja rentowności (pkt 6) — uczciwy werdykt

**Rentowność nadal NIE potwierdzona (0/10).**

- Monte Carlo (bootstrap, 10 000 ścieżek, ziarno 20261221) na holdoucie: P(PnL>0) — modele ML: LR 0,013, RF 0,333 (n=28, słaba moc), GB 0,081; strategie: MOM 0,135, TRD 0,135, MRV 0,000, BRK 0,192, DPM 0,017. 95% CI PnL/trade modeli w większości pod zerem.
- Koszty ×2/×3/×5: wszystko ujemne już przy ×1; wyższe koszty tylko pogłębiają straty monotonicznie (strategie przy ×5: −3,1k do −9,2k USD).
- Przeuczenie: AUC modeli prawie nie degraduje IS→OOS (0,56–0,59), więc klasyczne przeuczenie NIE tłumaczy wyników — znika ekonomia transakcji (PnL/trade WF dodatni → holdout ujemny). Strategie ujemne już in-sample.
- Nowe dane (2022-01-01 → 2023-12-21, nigdy nieużywane w v4/v5; modele trenowane tylko na starym okresie): AUC stabilne 0,585–0,589, PnL/trade modeli wokół zera (LR −0,00077, RF +0,00128, GB +0,00118); strategie ujemne poza TRD +2 083,7 USD (pojedynczy segment, zgodny z losowym rozrzutem, niepowtarzalny gdzie indziej).
- Ablacja: limit ekspozycji — jedyny element jednoznacznie pomocny (bez niego straty 3–5× większe; to kontrola ryzyka, nie przewaga). Trailing stop mieszany, filtr RSI pomaga tylko MRV, filtr trendu pomaga TRD a szkodzi DPM. Znalezisko: `backtest.run_backtest` w ogóle nie implementuje stop-loss (parametr ignorowany) — odnotowane w BUG_TRACKER do kolejnego audytu.

## Ocena

V6 zamyka klasę błędów „raport i strategie deklarują co innego, niż robi
kod": defensywa była kopią Mean Reversion, „transakcje" były
wykonaniami, wycena bez ceny produkowała fikcyjną stratę, a zlecenia
schodziły poniżej precyzji giełdy. Wszystko naprawione u przyczyny i
udowodnione testami padającymi przed poprawką. Niezmieniony pozostaje
werdykt ekonomiczny: system to solidna, uczciwie raportująca platforma
badawcza paper trading bez wykazanej przewagi po kosztach. Ścieżki
realnych zleceń nie istnieje.
