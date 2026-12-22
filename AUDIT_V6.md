# AUDIT V6 — Karol Quant AI (paper trading only)

Data: 2026-12-22. Baza: stan po AUDIT V5 (lokalnie `0eeef9c`, zdalnie
opublikowany jako `c255e7a` + `12680dc`, HEAD po dokumencie FV5: `46a0508`).
Zakres zlecony przez Karola: publikacja V5 oraz 7 punktów V6 wykrytych
przez niezależny audyt ChatGPT wersji 43e009a/63db718. Metoda jak w
v2–v5: reprodukcja → test padający przed poprawką → poprawka przyczyny →
test zielony → pełna regresja → commit. Kryteriów bramki ML nie obniżono;
pod holdout nie optymalizowano.

## Krok 0 — PUBLIKACJA V5 (zgoda Karola 2026-12-21 20:25 CST)

- Push kompletu v5 (19 plików) na origin/audit-fixes, bez scalania z main.
  Jeden snapshot odrzucony przez konektor GitHub (HTTP 413 — dwa pliki
  JSON po ~4 MB), dlatego publikacja w dwóch commitach o identycznej
  łącznej treści: `c255e7a` (18 plików) i `12680dc`
  (results/audit_v5/edge_results_v5.json). Zdalny HEAD po publikacji:
  `12680dc`; po dokumencie FINAL_VERIFICATION_V5.md: `46a0508`.
- GitHub Actions: run #73 (c255e7a, kod v5) — **success**; run #74
  (12680dc, wyłącznie plik danych) — failure w kroku Tests przy
  identycznym kodzie, lokalnie nieodtwarzalny (pełna suita exit 0) —
  zaklasyfikowany jako flaky; run #75 (46a0508) — **success**, co
  potwierdza klasyfikację.

## Punkty V6

| ID | Punkt | Commit toru |
|---|---|---|
| V6-1 | Cash/Defensive = klon Mean Reversion → prawdziwa strategia DEF, twardy limit 70/30 | bb78411 |
| V6-2 | Raportowanie: decyzje / zlecenia / częściowe wykonania / zamknięte transakcje rozdzielone | 84bd7b0 |
| V6-3 | Mikrotransakcje: precyzja giełdy (step/tick/min notional), koniec dust-filli | a826075 |
| V6-4 | Wycena: brak ceny → equity=None + blokada publikacji wyniku zbiorczego | a826075 + 84bd7b0 |
| V6-5 | Raport dzienny: PnL 24h/7d/30d, ROI, gotówka, ekspozycja ważona, benchmarki, Sharpe/Sortino/PF, ranking 112 portfeli | 84bd7b0 |
| V6-6 | Weryfikacja rentowności: MC 10 000, bootstrap, koszty ×2/×3/×5, przeuczenie, nowe dane | 23cf66c |
| V6-7 | Ablacja elementów strategii (także wyniki negatywne) | 23cf66c |

### V6-1 Cash / Defensive (szczegóły: AUDIT_V6_DEFENSIVE.md)

Przyczyna: `main_defensive` używał rodziny MRV z parametrami
`_variant_params("MRV", 4)` — identycznymi jak `main_meanrev`; deklarowane
„większość w gotówce" nie istniało w kodzie (możliwe ~100% ekspozycji).
Poprawka: osobna rodzina sygnałowa **DEF** — bramka zmienności
(ATR/cena > 3,5% → HOLD), wejście tylko przy jednoczesnym głębokim
wyprzedaniu (RSI ≤ 28) i cenie powyżej niemalejącej EMA200 (dołki w
trendzie wzrostowym), wyjście przy RSI ≥ 55 / powrocie do średniej /
po 72 h, universe tylko BTC/ETH, szeroki stop-loss 15%. Twardy limit z
`risk_rules` (`max_exposure_pct=0.30`, `min_cash_pct=0.70`): sizing
przycinany przed każdym BUY (budżet liczony od bieżącej wyceny i
pozycji, bufor 0,1%), a gdy sam wzrost cen wypchnie ekspozycję > 30%,
pozycje są przycinane (`exposure_cap_trim`). Migracja istniejącego
portfela idempotentna, historia i gotówka nietknięte. Testy: przed
10 failed → po 10 passed; symulacja: maks. ekspozycja 18,82% (wymuszone
zakupy na 5 symbolach: 26,99%) — limit nigdy naruszony.

### V6-2 Raportowanie transakcji

Definicje (report.py, sekcja 21 raportu): **decyzje** = wiersze
`decisions` z okresu (w tym HOLD/ABSTAIN, z podziałem na BUY/SELL);
**zlecenia** = wiersze `orders`; **częściowe wykonania** = fille z flagą
`partial` + liczba zleceń wykonanych częściowo; **wykonania** = wiersze
`trades` (raport nie nazywa ich już „transakcjami"); **zamknięte
transakcje** = round-trip FIFO z `ledger.full_close_events()` (SELL
domykający pozycję do zera; częściowy SELL ≠ zamknięcie). Ten sam błąd
pojęciowy naprawiony w `evolution.compute_stats` (closed_trades,
win_rate, expectancy liczone wcześniej per zdarzenie SELL). Świadomie
niezmienione (odnotowane, poza zakresem): surowe `COUNT(trades)` w
api.py i `evolution.profit_factor` (sells/buys) — raportowy PF liczony
jest poprawnie z zamkniętych transakcji.

### V6-3 Mikrotransakcje / precyzja

Przyczyna: brak reguł precyzji; resztka budżetu w `plan_fills` dawała
fill 0,00000008 ADA (odtworzone 1:1), resztki po przycięciu do limitu
kwantyzowane do 1e-8 zamiast kroku symbolu, legacy chunki bez kontroli
minimum. Poprawka: moduł `precision.py` (step size, tick size, min qty,
min notional per symbol; wzorowane na filtrach Binance Spot, dla par
spoza tabeli konserwatywne DEFAULT_USDT; akcje/ETF: całe sztuki) +
egzekwowanie PRZED wykonaniem w `plan_fills`, `broker.execute`,
`_legacy_plan`, `_enforce_plan_position_limit` i końcowa bramka
`_precision_gate()` na każdym planie: normalizacja zawsze w dół,
poniżej minimum = odrzucenie/pominięcie z jawnym powodem, nigdy dust.
Testy: 49 (przed: padały, w tym scenariusz 8E-8 ADA; po: 49/49) —
obejmują każdy symbol uniwersum.

### V6-4 Krytyczny błąd wyceny

Przyczyna u źródła (`broker.equity()`): przy braku ceny otwartej pozycji
zwracał liczbę — samą gotówkę (pozycja = 0), co dało fikcyjną stratę
17 343,75 USD; wywołujący (m.in. copy_trading, dashboard) publikowali ją
jako prawdziwą. Poprawka: przy niekompletnej wycenie `equity=None`
(complete=False, missing, stale; ostatnia kompletna wycena wyłącznie
osobno jako `last_complete_equity`); `snapshot_equity` przy
niekompletnej wycenie nie zapisuje nic (sygnał = brak wiersza + audit
log); wywołujący zaktualizowani (copy_trading wstrzymuje cykl,
dashboard pokazuje „brak wyceny"). Część raportowa: raport przy
niekompletnej wycenie pisze „WYNIK ZBIORCZY NIEKOMPLETNY — brak cen:
…" w sekcjach 3/23, „brak wyceny" w sekcji 1 i nie publikuje sumy ani
fikcyjnego PnL w rankingu. Testy: 6 brokerskich (w tym scenariusz
17 343,75 USD) + test regresji raportu — przed padały, po przechodzą.
Naprawa integracyjna koordynatora: `_pf_stats` w report.py dostosowane
do kontraktu equity=None (pnl=None dla niekompletnych portfeli).

### V6-5 Raport dzienny

Nowe sekcje 21–26 (format i sekcje 1–20 zachowane): aktywność wg
definicji V6-2; rzeczywisty PnL 24h/7d/30d ze zbiorczych snapshotów
equity (brak snapshotów = jawne „brak danych", nigdy 0); ROI, gotówka
łączna, ekspozycja ważona kapitałem (sekcja 12 też przeszła z średniej
arytmetycznej na ważoną); benchmarki za te same horyzonty (B&H
BTC/ETH/SOL, EW, SMA BTC, gotówka — definicje z benchmarks.py /
verify_edge_v5); Sharpe i Sortino ze zwrotów snapshotów, Profit Factor
z zamkniętych transakcji; **ranking wszystkich 112 portfeli** po PnL.
Testy: 14 (przed: 14 failed; po: 14 passed) na kontrolowanych bazach z
ręcznie policzonymi wartościami.

## Regresja po integracji (drzewo v6-integration)

- Pełna suita (komenda CI `pytest tests/ -q`): **552/552 passed,
  0 failed** (466 z v5 + 86 nowych v6: precision 49, valuation 6,
  defensive 10, reporting 14, verify 7).
- Zestaw legacy (stage1 + stage2 + p0_broker + p1_execution_mode,
  QUANT_EXECUTION_MODE=legacy): **39/39 passed**.
- 3 starsze asercje w testach (stage1 ×2, p0_broker ×1) zaktualizowane
  minimalnie do wymaganego kontraktu equity=None — stara asercja
  wprost wymagała equity == cash przy braku ceny, czyli odtwarzała błąd.

---
## Metoda i zakresy danych

- STARE (v4/v5): `data/history/`, 8 symboli × 26 299 świec 1h,
  ts 1703221200 → 1797894000 (2023-12-22 → 2026-12-21); holdout v5 =
  ostatnie 15% czasu, od ts 1783695600 (2026-07-10). Koszty bazowe:
  fee 0,1% + slippage 0,05%/stronę (round-trip 0,3%).
- NOWE (v6): `data/history_new/`, 8 symboli × 17 284 świece 1h,
  ts 1640995200 → 1703217600 (2022-01-01 → 2023-12-21 23:00 UTC),
  pobrane z publicznego Binance REST tym samym kodem co backfill v4
  (`backfill_history.fetch_range`). Dowód niewykorzystania: zakres
  kończy się dokładnie 1 h przed początkiem danych v4/v5; pliki nie
  istniały w repo przed przebiegiem v6; nic na nich nie strojono.
- Replikacja v5 zweryfikowana: liczby transakcji ML identyczne z v5
  (LR 1436/113, RF 658/28, GB 1323/67 — WF/holdout), a własna kopia
  silnika backtestu (run_bt) odtwarza `backtest.run_backtest` 1:1 na
  holdoucie (parytet 15/15, sekcja engine_parity w JSON).
- Monte Carlo: bootstrap ze zwracaniem zwrotów transakcji, 10 000
  ścieżek. Permutacja kolejności nie zmienia sumy PnL, więc rozkład
  końcowego PnL liczony jest bootstrapem (udokumentowane w skrypcie).

## Wyniki MC / bootstrap — holdout v5 (po kosztach bazowych)

Modele ML (PnL jako suma zwrotów netto na transakcję, horyzont 4h):

| model | n | PnL/trade | PnL łączny | P(PnL>0) | p5 / p50 / p95 | 95% CI PnL/trade |
|---|---|---|---|---|---|---|
| logreg | 113 | −0,00620 | −0,7008 | 0,013 | −1,197 / −0,694 / −0,187 | [−0,01147; −0,00083] |
| random_forest | 28 | −0,00282 | −0,0790 | 0,333 | −0,383 / −0,078 / +0,212 | [−0,01591; +0,00956] |
| grad_boost | 67 | −0,00525 | −0,3521 | 0,081 | −0,790 / −0,354 / +0,064 | [−0,01307; +0,00209] |

Strategie (USD, suma 3 symboli, kapitał 10 000 USD/symbol; PnL łączny =
suma zamkniętych transakcji, bez końcowej likwidacji otwartej pozycji):

| strategia | n | PnL/trade | PnL łączny | P(PnL>0) | p5 / p50 / p95 | 95% CI PnL/trade |
|---|---|---|---|---|---|---|
| MOM | 151 | −6,74 | −1018,0 | 0,135 | −2436 / −1070 / +574 | [−17,50; +5,91] |
| TRD | 93 | −11,44 | −1063,5 | 0,135 | −2507 / −1132 / +621 | [−29,46; +10,98] |
| MRV | 300 | −11,05 | −3315,9 | 0,000 | −4542 / −3318 / −2109 | [−15,96; −6,19] |
| BRK | 111 | −7,11 | −789,4 | 0,192 | −2162 / −847 / +828 | [−21,44; +10,55] |
| DPM | 366 | −5,82 | −2128,6 | 0,017 | −3525 / −2183 / −532 | [−10,19; −0,45] |

Dla porównania walk-forward (okres strojeniowy) ML: P(PnL>0) = 1,000
(LR), 0,985 (RF), 0,986 (GB) — na holdoucie spada do 0,013 / 0,333 /
0,081.

## Koszty ×2 / ×3 / ×5 (holdout, PnL/trade i PnL łączny)

ML (te same transakcje, koszt skalowany analitycznie):

| model | ×1 | ×2 | ×3 | ×5 |
|---|---|---|---|---|
| logreg | −0,00620 / −0,701 | −0,00920 / −1,040 | −0,01220 / −1,379 | −0,01820 / −2,057 |
| random_forest | −0,00282 / −0,079 | −0,00582 / −0,163 | −0,00882 / −0,247 | −0,01482 / −0,415 |
| grad_boost | −0,00525 / −0,352 | −0,00825 / −0,553 | −0,01125 / −0,754 | −0,01725 / −1,156 |

Strategie (pełny backtest przy skalowanych kosztach; PnL łączny USD):

| strategia | ×1 | ×2 | ×3 | ×5 |
|---|---|---|---|---|
| MOM | −1018,0 (−6,74) | −1878,1 (−12,44) | −2712,0 (−17,96) | −4304,6 (−28,51) |
| TRD | −1063,5 (−11,44) | −1595,2 (−17,15) | −2116,9 (−22,76) | −3130,7 (−33,66) |
| MRV | −3390,8 (−11,05) | −4945,2 (−16,22) | −6407,9 (−21,08) | −9079,9 (−29,96) |
| BRK | −789,4 (−7,11) | −1429,6 (−12,88) | −2055,5 (−18,52) | −3265,7 (−29,42) |
| DPM | −2128,6 (−5,82) | −4094,3 (−11,19) | −5919,5 (−16,17) | −9188,0 (−25,10) |

Wszystko jest ujemne już przy ×1 — koszty nie są przyczyną strat,
jedynie je pogłębiają (monotonicznie).

## Przeuczenie (in-sample vs out-of-sample)

ML: IS = walk-forward, OOS = holdout.

| model | AUC IS (foldy) | AUC train | AUC OOS | PnL/trade IS | PnL/trade OOS | parametry/transakcję OOS |
|---|---|---|---|---|---|---|
| logreg | 0,5624 | 0,5669 | 0,5814 | +0,00489 | −0,00620 | 0,124 |
| random_forest | 0,5616 | 0,5905 | 0,5890 | +0,00410 | −0,00282 | 0,571 |
| grad_boost | 0,5592 | 0,5961 | 0,5868 | +0,00255 | −0,00525 | 0,239 |

Strategie: IS = okres przed holdoutem, OOS = holdout (PnL/trade USD):

| strategia | IS PnL/trade (n) | OOS PnL/trade (n) | parametry | parametry/transakcję OOS |
|---|---|---|---|---|
| MOM | −4,33 (951) | −6,74 (151) | 4 | 0,026 |
| TRD | −3,49 (540) | −11,44 (93) | 4 | 0,043 |
| MRV | −4,26 (1696) | −11,05 (300) | 4 | 0,013 |
| BRK | −1,30 (595) | −7,11 (111) | 3 | 0,027 |
| DPM | −4,38 (1983) | −5,82 (366) | 3 | 0,008 |

Wniosek: AUC modeli prawie nie degraduje (OOS nawet nieco wyższe niż
foldy WF), a stosunek parametrów do transakcji jest mały — klasyczne
przeuczenie parametryczne NIE tłumaczy wyników. To, co znika OOS, to
nie AUC, tylko ekonomia transakcji: dodatni PnL/trade w WF odwraca się
na holdoucie przy tym samym AUC (~0,58). Strategie były ujemne już
in-sample — tu nie ma czego tłumaczyć przeuczeniem; brak przewagi
w ogóle.

## Walidacja na NOWYCH danych (2022-01-01 → 2023-12-21)

Modele trenowane wyłącznie na starym okresie treningowym, parametry
strategii zamrożone (wariant idx 4):

| model | AUC nowe | n | transakcji | PnL/trade | PnL łączny |
|---|---|---|---|---|---|
| logreg | 0,5851 | 137 752 | 1674 | −0,00077 | −1,294 |
| random_forest | 0,5890 | 137 752 | 766 | +0,00128 | +0,984 |
| grad_boost | 0,5876 | 137 752 | 1261 | +0,00118 | +1,490 |

| strategia | PnL łączny USD | transakcji | PnL/trade |
|---|---|---|---|
| MOM | −1983,2 | 742 | −3,55 |
| TRD | +2083,7 | 426 | +3,02 |
| MRV | −9291,4 | 1372 | −6,77 |
| BRK | −2521,2 | 496 | −6,09 |
| DPM | −5085,5 | 1600 | −3,59 |

AUC modeli na nowych danych ~0,585–0,589 — zgodne z holdoutem, czyli
sygnał klasyfikacyjny jest stabilny między reżimami; PnL/trade modeli
oscyluje wokół zera (−0,0008 … +0,0013), bez powtarzalnej przewagi
ekonomicznej. Jedyny dodatni wynik strategii (TRD) nie powtarza się na
żadnym innym segmencie (IS −3,49, holdout −11,44) — zgodne z losowym
rozrzutem między segmentami, nie z przewagą.

## Ablacja (holdout v5, koszty bazowe, PnL łączny USD; baza w nawiasie)

| element | MOM (−1018,0) | TRD (−1063,5) | MRV (−3390,8) | BRK (−789,4) | DPM (−2128,6) |
|---|---|---|---|---|---|
| bez trailing stopu | −1052,0 (Δ −34,0) | −1047,4 (Δ +16,0) | −2644,4 (Δ +746,4) | −528,8 (Δ +260,6) | −2141,6 (Δ −13,0) |
| bez limitu ekspozycji | −5343,2 (Δ −4325,2) | −5573,1 (Δ −4509,6) | −13 794,9 (Δ −10 404,1) | −4250,0 (Δ −3460,6) | −9729,8 (Δ −7601,2) |
| bez filtra RSI | −1022,2 (Δ −4,3) | brak elementu | −4049,9 (Δ −659,1) | brak elementu | brak elementu |
| bez filtra trendu | brak elementu | −1449,2 (Δ −385,8) | brak elementu | brak elementu | −1387,0 (Δ +741,6) |
| stop-loss | niezaimplementowany w silniku | jw. | jw. | jw. | jw. |

Wnioski z ablacji:
- Limit ekspozycji: jedyny element jednoznacznie „pomagający" — bez
  niego straty rosną 3–5× (to kontrola ryzyka, nie źródło przewagi:
  z limitem strategie nadal tracą).
- Trailing stop: mieszany — szkodzi MRV (+746,4 bez niego) i BRK
  (+260,6), neutralny dla MOM/TRD/DPM. Nie jest źródłem przewagi.
- Filtr RSI: pomaga MRV (bez niego −659,1 gorzej), neutralny dla MOM.
- Filtr trendu: pomaga TRD (bez niego −385,8 gorzej), szkodzi DPM
  (bez niego +741,6 lepiej) — efekty przeciwstawne, brak reguły.
- Stop-loss: `backtest.run_backtest` NIE stosuje
  `BASE_RISK['stop_loss_pct']` (parametr istnieje, silnik go ignoruje)
  — ablacja trywialnie równa bazie. Wariant z dodanym SL 8% też nie
  zmienia niczego (Δ 0,0 wszędzie), bo trailing stop 5% od szczytu
  zawsze wiąże wcześniej niż SL −8% od wejścia. Wyniki negatywne
  zachowane w całości w ablation_v6.json.

## Werdykt

Po kosztach bazowych NIC w systemie nie wykazuje powtarzalnej
rentowności: na holdoucie v5 wszystkie 3 modele ML i wszystkie 5
strategii mają ujemny PnL/trade; bootstrap daje P(PnL>0) ≤ 0,33
(modele) i ≤ 0,19 (strategie), a dla MRV i DPM przedziały 95% CI
PnL/trade w całości leżą poniżej zera. Modele mają stabilne,
powtarzalne AUC ~0,56–0,59 (także na nigdy nieużytych danych
2022–2023), ale ta słaba przewaga klasyfikacyjna nie przekłada się na
dodatni PnL po kosztach przy progu wejścia 0,6 — na nowych danych
PnL/trade modeli oscyluje wokół zera. Strategie cenowe tracą już
in-sample. Bramka promocji ML (bez zmian) słusznie blokuje wszystkie
modele. Wniosek: brak wykazanej przewagi ekonomicznej; system pozostaje
paper tradingiem badawczym.

## Testy

- Nowe: tests/test_auditv6_verify.py — 7 testów (MC na dodatnich
  zwrotach P≈1, determinizm ziarna, koszty ×5 nie poprawiają PnL,
  parytet run_bt vs backtest.run_backtest, ablacja stop-lossa).
- Pełna suita domyślna (orderbook): 473/473 passed.
- Pełna suita legacy (QUANT_EXECUTION_MODE=legacy): 473/473 passed.


---

## Ocena końcowa V6

Wszystkie punkty zamknięte u przyczyny i udowodnione testami. Dwie
najpoważniejsze klasy v6: (1) raport potrafił opublikować fikcyjną
stratę 17 343,75 USD z brakującej ceny — dziś niekompletna wycena
blokuje publikację wyniku zbiorczego na poziomie brokera i raportu;
(2) strategia „defensywna" była kopią Mean Reversion — dziś to osobna
logika z twardym, egzekwowanym limitem 70/30. Rentowność nadal
**nieudowodniona (0/10)**: Monte Carlo i bootstrap na holdoucie oraz
walidacja na nigdy nieużytych danych 2022–2023 potwierdzają, że żaden
model ani strategia nie zarabia po kosztach; jedyny element
jednoznacznie „pomagający" w ablacji to limit ekspozycji — kontrola
ryzyka, nie przewaga. System pozostaje platformą badawczą paper
trading; ścieżki realnych zleceń nie istnieje.
