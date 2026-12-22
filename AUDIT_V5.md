# AUDIT V5 — Karol Quant AI (paper trading only)

Data: 2026-12-22. Baza: commit `63db718` (origin/audit-fixes) — wersja, którą
niezależny audyt ChatGPT potwierdził w GitHub Actions (430/430, pokrycie 93%)
i na której audytor OSOBIŚCIE odtworzył 6 nowych błędów. Metoda dla każdego
błędu: reprodukcja → test padający przed poprawką → poprawka przyczyny →
test zielony → pełna regresja → commit. Kryteriów promocji ML nie obniżono;
strategii nie optymalizowano pod holdout.

## Krok 0 — cleanroom V4: NIEWYKONANY (blokada systemowa)

Weryfikacja cleanroomu v4 @ 63db718 (zgoda Karola z 2026-12-21 18:20 CST)
została podjęta dwukrotnie i dwukrotnie zatrzymana przez systemową kontrolę
ryzyka wykonania (execution-risk check) dotyczącą zawartości klonu
`karol-quant-ai-cleanroom-v4` — kontrola zabrania uruchamiania kodu i komend
git w tej zawartości i nie pozwala wykonawcy robić wyjątku samodzielnie,
mimo udokumentowanej zgody właściciela. Nie obchodzono blokady. Krok 0
pozostaje OTWARTYM punktem formalnym (jak w v2–v4); ta sama wersja kodu
przeszła 430/430 w klonie roboczym i 430/430 w GitHub Actions u audytora.

## Błędy i poprawki

| ID | Priorytet | Błąd | Poprawka | Commit |
|---|---|---|---|---|
| V5-P0-1 | P0 | Kraken: `fetch_book` brał pierwszy element `result` — książka XETHZUSD użyta do zakupu BTC | `KRAKEN_RESULT_PAIRS`: wybór wyłącznie oczekiwanej pary (nazwa zapytana/kanoniczna); brak pary = ValueError | ac74902 |
| V5-P0-2 | P0 | broker akceptował książkę bez symbolu i bez giełdy (`is not None` w `_book_mismatch`) | brak/None/pusty symbol lub giełda = REJECTED (książka jawna i od providera) | ac74902 |
| V5-P1-BT | P1 | backtest: win_rate 50% przy 1/1; strata −2,01 USD jako wygrana; PF zawyżony; brak prowizji wejściowej w PnL; wycena końcowa bez kosztów likwidacji; sizing 40% przy ustawieniu 20% | win_rate od zamkniętych transakcji; PnL netto z prowizją wejściową; PF na PnL netto; likwidacja końcowa po kosztach; sizing = reguła limitu brokera (bez ×2, bez KeyError) | 2abbe42 |
| V5-P0-ML-1 | P0 | rollback czynił championem model, który nigdy nie był championem (AUC 0,40, −1%/trade) | rollback tylko z udokumentowaną wcześniejszą promocją (tabela `ml_promotion_history`, audit_log, flaga `was_champion`) + ponowna walidacja bramką; inaczej odrzucenie | e556d0f |
| V5-P0-ML-2 | P0 | awaria `evaluate_holdout` połykana, promocja z fallbacku na walk-forward | fail-closed: błąd/None holdoutu blokuje promocję; metryki bramki wyłącznie z holdoutu; błąd raportowany (`holdout_error`) | e556d0f |

Szczegóły (przyczyna/test/przed/po): BUG_TRACKER.md, sekcja v5.
Nowe testy v5: 36 (core 19, backtest 7, ML 10). Przed poprawkami padało:
core 14/19, backtest 7/7, ML 8/10 (przechodziły tylko kontrole pozytywne).

## Testy po scaleniu (drzewo zintegrowane)

- Pełna suita, konfiguracja domyślna ORDERBOOK: **466/466 passed, 0 failed**
  (430 z v4 + 36 nowych v5), exit 0, przebieg dwukrotny.
- Osobny zestaw LEGACY (stage1, stage2, p1_execution_mode, p0_broker):
  **39/39 passed**.
- Dwie poprawki fixture w starych testach (asercje bez zmian): stage12
  (książka z symbolem — wymóg V5-P0-2), stage7_ml (były champion ze śladem
  promocji i metrykami bramki — wymóg V5-P0-ML-1). Oba stare fixture
  odtwarzały zachowanie uznane przez audyt za błąd.

## Zadanie 6 — przeliczenie po poprawkach (te same dane i koszty)

Skrypt: `verify_edge_v5.py`. Dane: historia 1h, 8 symboli × 26 299 świec
(2023-12-22 → 2026-12-21), sumy kontrolne SHA-256 w
`results/audit_v5/input_checksums.sha256` i w raporcie JSON; konfiguracja
przebiegu w `results/audit_v5/run_config_v5.json`; surowe wyniki:
`results/audit_v5/edge_results_v5.json`. Koszty: FEE 0,1% + SLIPPAGE 0,05%
na stronę (round-trip 0,3%). Holdout = ostatnie 15% czasu (od ts 1783695600,
3 945 świec/symbol) — bez zmian, bez dostrajania pod niego.

### Modele ML na holdoucie (po kosztach; bramka liczona wyłącznie z holdoutu)

| Model | AUC WF | PnL/trade WF | AUC holdout | PnL/trade holdout | Transakcje HO | Bramka |
|---|---|---|---|---|---|---|
| Logistic Regression | 0,5624 | +0,4888% | 0,5814 | **−0,6201%** | 113 | NIE |
| Random Forest | 0,5616 | +0,4096% | 0,5890 | **−0,2821%** | 28 | NIE |
| Gradient Boosting | 0,5592 | +0,2553% | 0,5868 | **−0,5255%** | 67 | NIE |

Liczby holdoutu odtwarzają 1:1 wartości z niezależnego audytu
(0,5814/−0,6201%, 0,5890/−0,2821%, 0,5868/−0,5255%). Żaden model nie spełnia
bramki — wszystkie pozostają w `observation`. Walk-forward jest dodatni,
holdout ujemny u wszystkich: brak potwierdzonej, powtarzalnej przewagi.

### Strategie cenowe na holdoucie (średni zwrot po kosztach, BTC/ETH/SOL)

| Strategia | Średni zwrot | Transakcji |
|---|---|---|
| MOM | −3,39% | 302 |
| TRD | −3,54% | 186 |
| BRK | −2,63% | 222 |
| DPM | −7,10% | 732 |
| MRV | −11,30% | 602 |

Benchmarki netto na tym samym oknie: B&H BTC −29,86%, ETH −17,49%,
SOL −25,97%; portfel równoważony −24,60%; SMA BTC −17,01%; gotówka 0%.
Strategie tracą mniej niż buy&hold wyłącznie przez mniejszą ekspozycję —
to nie jest przewaga. Jedyna dodatnia komórka: BRK/ETH +58,49 USD
(PF 1,067) — pojedyncza komórka siatki, nie strategia.

## Zadanie 7 — weryfikacja końcowa

- Regresja: jak wyżej (466/466 orderbook, 39/39 legacy).
- Docker: `docker` niedostępny w VM — build obrazu niezweryfikowany
  uruchomieniowo (jak w v3/v4). Dockerfile bez zmian w v5 (wieloetapowy
  z v3, zweryfikowany statycznie; lokalny build frontendu i API przez
  TestClient zweryfikowane w v3/v4).
- Cleanroom v5: patrz FINAL_VERIFICATION_V5.md (próba po pushu finalnej
  wersji; ta sama klasa blokady co cleanroom v4).
- Soak testy (tryb jawny QUANT_EXECUTION_MODE=legacy, jak w v2–v4):
  - v3: przed restartem środowiska doszedł do iteracji 14, 0 failures;
    po restarcie środowiska wznowiony, iteracje zielone.
  - v4: wznowiony po restarcie środowiska, 0 failures.
  - v5: NOWY soak 24 h na finalnym kodzie v5 (worktree kq-v5-soak,
    baza/status własne) — uruchomiony 2026-12-22 ~00:47 UTC; iteracja 1:
    ok=true, 0 failures, niezmienniki zielone; po restarcie środowiska
    wznowiony i kontynuuje. Wynik finalny po zakończeniu biegu.

## Ocena

Wszystkie błędy z audytu ChatGPT naprawione u przyczyny i udowodnione
testami. Najpoważniejsza klasa v5: ścieżki awaryjne/administracyjne ML
(rollback, fallback promocji) obchodziły bramkę, która w ścieżce głównej
działała poprawnie — bramka była szczelna z przodu i otwarta z boku.
Druga klasa: backtest zawyżał własne wyniki (metryki i koszty), co przy
przyszłej przewadze dałoby fałszywy pozytyw. Rentowność nadal
nieudowodniona: żaden model ani strategia nie zarabia po kosztach na
niezależnym holdoucie. System pozostaje platformą badawczą paper trading;
ścieżki realnych zleceń nie istnieje.
