# WALIDACJA ML — Audyt v2 (2026-12-21), P0-8 / P2-16 / P2-20

# Dodatek: Audyt v3 (2026-12-21), strumień ML — P0-5 i P8

## P0-5: leakage przez luki w danych (etykiety wierszowe)

Przyczyna: `build_dataset()` liczył etykiety `df["close"].shift(-horizon)`
WIERSZOWO per symbol. Po luce czasowej (brakujące świece) etykieta próbki
sprzed luki sięgała ceny PO luce — z przyszłości względem nominalnego
końca okna etykiety — a purge/embargo liczone od startu próbki tego nie
widziały.

Reprodukcja (test obowiązkowy, `tests/test_auditv3_ml.py`): frames() z
audytu v2; T = początek drugiego foldu testowego; usunięto 12 h świec ETH
bezpośrednio przed T (BTC kompletne); close ETH od T do T+3h pomnożono x5.
PRZED poprawką zmieniały się dokładnie **4 etykiety treningowe** foldu 2
(próbki ETH o ts = T-16h..T-13h). Test przed poprawką padał z komunikatem
o 4 zmienionych etykietach; po poprawce przechodzi.

Poprawka:
1. Etykieta liczona CZASOWO: świeca docelowa to świeca tego symbolu o
   `ts == t + horizon*świeca`. Brak takiej świecy (luka / koniec danych)
   => próbka ODRZUCONA z datasetu. Metas niosą `label_end_ts`
   (3. element: `(ts, symbol, label_end_ts)`).
2. Purge w `_time_folds`, `evaluate_holdout` i kalibracji liczony od
   `label_end_ts`: próbka treningowa dopuszczona tylko gdy
   `label_end_ts <= test_start - embargo_sec`, `embargo_sec >=
   horizon*świeca`. Kalibracja: `_calibration_split()` — próbki
   kalibracyjne zaczynają się dopiero po `label_end_ts` ostatniej próbki
   fit + embargo.
3. `_returns_for_metas()` (PnL) liczy zwroty tak samo czasowo
   (close@label_end_ts / close@ts), nie przez `shift`.

Po poprawce: zmiana cen ETH po T nie zmienia żadnej etykiety treningowej,
a 4 próbki przecinające lukę są odrzucane (assert w teście).

## P8: bramka promocji

Przyczyna: pierwszy model zostawał championem tylko dlatego, że champion
nie istniał (awans automatyczny w `train_candidates`), mimo auc_oos
0,4525 i ujemnego PnL. Poprawka `_promotion_decision()`: awans — także
pierwszego modelu (`champ_metrics=None`) — wymaga łącznie:
(a) >= 10 transakcji OOS, (b) `auc_oos >= 0.52`, (c) `pnl_per_trade > 0`
po kosztach — auc i PnL z tego samego zbioru OOS; gdy champion istnieje,
dodatkowo (d) PnL lepszy od championa i (e) `auc_oos >= champion_auc -
0.01` (tolerancja zaostrzona z 0.02). W `train_candidates` bramka liczona
jest na niezależnym holdoucie challengera (fallback: walk-forward OOS);
model niespełniający warunków dostaje status **`observation`** (nie
`challenger`), a powód odrzucenia trafia do raportu treningu
(`challenger_rejected_reason`) i logu audytu.

## Metryki przeliczone po poprawce (2026-12-21)

Benchmark syntetyczny z testów (frames(): BTC+ETH, spacer losowy) —
walk-forward OOS / holdout:

| model | WF auc_oos | WF pnl/trade | WF trades | HO auc_oos | HO pnl/trade | HO trades |
|---|---|---|---|---|---|---|
| logreg | 0.4562 | -0.002841 | 83 | 0.5949 | -0.004390 | 1 |
| random_forest | 0.4661 | -0.002253 | 86 | 0.6064 | +0.000043 | 10 |
| grad_boost | 0.5367 | -0.000687 | 189 | 0.6157 | +0.003492 | 37 |

Dane rzeczywiste z repo (audit-snapshot, baza odtworzona offline z dumpu
SQL; 8 symboli rdzeniowych config.CRYPTO_SYMBOLS x 505 świec 1h;
dataset: 3528 próbek, 441 unikalnych timestampów) — walk-forward OOS /
holdout:

| model | WF auc_oos | WF pnl/trade | WF trades | HO auc_oos | HO pnl/trade | HO trades |
|---|---|---|---|---|---|---|
| logreg | 0.4802 | -0.003281 | 104 | 0.4206 | 0.000000 | 0 |
| random_forest | 0.4765 | +0.005693 | 1 | 0.5744 | -0.001041 | 4 |
| grad_boost | 0.4866 | -0.000831 | 152 | 0.4906 | -0.001336 | 24 |
| ensemble | 0.4822 | -0.001400 | 54 | 0.4950 | 0.000000 | 0 |

Wniosek uczciwy: na danych rzeczywistych ze snapshotu ŻADEN model nie
spełnia bramki P8 (auc_oos >= 0.52 i pnl/trade > 0 przy >= 10
transakcjach) — wszystkie pozostałyby w statusie `observation`. Nie ma
podstaw, by którykolwiek z bieżących modeli był championem. Uwaga:
okno danych snapshotu to tylko ~21 dni świec 1h (505/symbol); do
wiarygodnej walidacji potrzebna jest dłuższa historia. Modele z
audit-snapshot/models-b64 pochodzą sprzed poprawek leakage v2/v3 — ich
metryk nie wolno cytować jako aktualnych.

Testy: `tests/test_auditv3_ml.py` (11 testów: scenariusz luki, odrzucanie
próbek przecinających lukę, label_end_ts w metas, purge od label_end,
split kalibracji, bramka promocji x5, status observation) +
`tests/test_auditv2_ml_leakage.py` + `tests/test_stage7_ml.py` — zielone
po poprawce (szczegóły w raporcie commita).

## Wykryty błąd: data leakage w walk-forward (P0)

Stan przed poprawką (ml_engine.py @ 487dc6b):
- build_dataset() łączył próbki ze wszystkich symboli i sortował po czasie.
- walk_forward() i walk_forward_pnl() dzieliły ZBIÓR WIERSZY na foldy co
  `fold` wierszy, z embargo = horizon WIERSZY.
- Przy 8 symbolach o wspólnych timestampach granica foldu przecinała jeden
  timestamp: próbki treningowe z tego samego momentu co testowe, a etykiety
  treningowe (horyzont H świec) nachodziły na okres testowy — brak purge.
  Embargo w wierszach ≈ H/8 świec zamiast H świec.
- _calibrate(): CalibratedClassifierCV(cv=3) — losowe foldy mieszają
  przyszłość z przeszłością przy kalibracji prawdopodobieństw.
- Konsekwencja: historyczne metryki AUC/PnL modeli były ZAWYŻONE w sposób
  niemożliwy do odtworzenia na żywych danych. Nie wolno ich używać.

## Poprawka (batch 6, ml_engine.py)

1. Podział po czasie rzeczywistym: granice foldów na unikalnych
   timestampach; wszystkie próbki z jednego timestampa trafiają w całości
   do train albo test.
2. Purge: próbki treningowe, których okno etykiety [ts, ts + H·świeca]
   nachodzi na początek testu, są usuwane z treningu.
3. Embargo czasowe ≥ H świec między końcem treningu (po purge) a początkiem
   testu.
4. Kalibracja chronologiczna: fit na pierwszych 80% czasu treningu,
   kalibracja na ostatnich 20% (bez losowych foldów).
5. Niezależny holdout: ostatnie 15% czasu zarezerwowane poza walk-forward
   i wyborem championa; metryki holdoutu raportowane w rekordzie modelu.
6. Champion–Challenger (P2-20): awans wymaga pnl_per_trade po kosztach
   lepszego niż champion ORAZ auc_oos ≥ champion − 0,02; powód odrzucenia
   zapisywany w raporcie treningu. Wersjonowanie i rollback istniały i
   zostały zachowane.

## Dowód braku leakage (testy, tests/test_auditv2_ml_leakage.py)

- Test-dowód: modyfikacja cen PO czasie T nie zmienia etykiet ani predykcji
  próbek o ts ≤ T oraz nie zmienia podziału foldów.
- Żaden timestamp nie występuje jednocześnie w train i test tego samego
  foldu.
- Minimalna przerwa czasowa train→test ≥ horizon × 3600 s.
- Wyniki: testy leakage + test_stage7_ml.py — 21/21 zielonych po poprawce;
  przed poprawką testy odtwarzające padały na starym podziale wierszowym.

## Metryki po poprawce

Metryki zostały przeliczone na syntetycznym benchmarku w testach (nie na
danych produkcyjnych). Zgodnie z zasadą audytu nie zachowano żadnych
historycznych metryk sprzed poprawki jako wiarygodnych; modele produkcyjne
wymagają retreningu na poprawionym walk-forward, zanim ich AUC/PnL będą
znowu cytowane. Pierwszy retrening nastąpi przy kolejnym cyklu z nowymi
danymi (throttle treningu w train_candidates).

## Pozostałe zasady (P2-16)

- Preprocessing: wskaźniki w indicators.py są przyczynowe (rolling wstecz,
  brak shiftów w przyszłość) — zweryfikowano w ramach audytu ML.
- Predykcje na żywo: predict_for_symbol zwraca ABSTAIN przy braku modelu
  lub danych — brak danych jest oznaczany, nie zgadywany.

---

# Dodatek: Audyt v4 (2026-12-21), tor DATA — zadania 7, 8, 9, 13

## Zad. 7: konserwatywny czas dostępności ujawnien polityków

`politicians.py`: rekord z samą datą publikacji (bez godziny) miał
`disclosed_at` = północ UTC dnia publikacji, co zakładało dostępność
od początku dnia — nieuprawnione. Teraz (`_parse_disclosed_at`):
rekord tylko z datą -> dostępność od **następnego dnia 00:00 UTC**
(później, więc bardziej konserwatywnie, niż koniec dnia publikacji
23:59:59 UTC); rekord z pełnym timestampem zachowuje dokładny czas;
`transaction_date` bez zmian. Testy point-in-time w
`tests/test_auditv3_politicians.py`: sygnał z `as_of` w dniu publikacji
(także 23:59:59) transakcji NIE widzi, od następnego dnia 00:00 UTC
widzi. Przed poprawką 3 nowe testy padały; po poprawce plik 9/9 zielony.

## Zad. 8: rozbudowana historia ML (backfill)

Skrypt `backfill_history.py` (Binance klines REST, paginacja startTime,
wznawialność, dedup) pobrał świece 1h z publicznego mirrora
`data-api.binance.vision` (config.BINANCE_BASE). Uwaga sieciowa:
`api.binance.com` zwraca z tego środowiska **HTTP 451** (restricted
location) — mirror Vision działa (HTTP 200) i to on jest źródłem.
Dane zapisane w `data/history/` (katalog `data/` jest w `.gitignore`
— danych NIE commitujemy; commitowany jest kod i ta dokumentacja).
Weryfikacja jakości po pobraniu: dla każdego symbolu 0 luk >1h,
0 duplikatów, 0 nulli.

| symbol | świec 1h | od (UTC) | do (UTC) | źródło |
|---|---|---|---|---|
| BTCUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |
| ETHUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |
| SOLUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |
| XRPUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |
| DOGEUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |
| ADAUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |
| LINKUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |
| AVAXUSDT | 26299 | 2023-12-22 05:00 | 2026-12-21 23:00 | Binance Vision klines |

Razem 210 392 świece (vs ~505/symbol, tj. ~21 dni, w snapshocie v3).
Wszystkie symbole z config.CRYPTO_SYMBOLS mają pełne 3 lata historii.

## Zad. 9: spójne koszty

Rozjazd znaleziony: `benchmarks.py` liczył WSZYSTKIE benchmarki bez
kosztów, podczas gdy backtest/broker/ML liczą netto z config
(prowizja 0,1% + poślizg 0,05% za stronę; round-trip 0,3%).
Ujednolicono: benchmarki są NETTO z jednej stawki
`benchmarks.per_side_cost_rate() = config.FEE_RATE + config.SLIPPAGE_RATE`
(B&H/BTC: wejście+wyjście; EW: wejście/wyjście + turnover rebalansowania;
SMA: koszt każdej zmiany pozycji); raport benchmarków ma pole
`cost_per_side`. Broker orderbook: prowizja per giełda z
config.EXCHANGE_FEES (domyślna binance = FEE_RATE), poślizg = rzeczywisty
spread książki (model wykonania, nie założenie benchmarku); broker legacy:
poślizg bazowy = SLIPPAGE_RATE + premia za ruch/zmienność. Spójności
pilnuje `tests/test_auditv4_costs.py` (5 testów; przed poprawką padały).

## Zad. 13: weryfikacja przewagi (verify_edge_v4.py, dane z zad. 8)

Kryteria promocji v3 BEZ ZMIAN (>=10 transakcji OOS, AUC OOS >= 0,52,
PnL/trade > 0 po kosztach). Koszty: round-trip 0,003 (config).

### ML — walk-forward (foldy na pełnej historii) i niezależny holdout
(ostatnie 15% czasu; model trenuje tylko na danych sprzed holdoutu).
Uwaga metodologiczna: foldy walk-forward obejmują też okres holdoutu,
więc rozstrzygającym testem niezależnym jest holdout — to na nim stoi
bramka promocji (jak w train_candidates).

| model | WF AUC | WF PnL/trade | WF transakcji | HO AUC | HO PnL/trade | HO transakcji | bramka |
|---|---|---|---|---|---|---|---|
| logreg | 0,5624 | +0,004888 | 1436 | 0,5814 | -0,006201 | 113 | NIE (HO PnL <= 0) |
| random_forest | 0,5616 | +0,004096 | 658 | 0,5890 | -0,002821 | 28 | NIE (HO PnL <= 0) |
| grad_boost | 0,5592 | +0,002553 | 1323 | 0,5868 | -0,005255 | 67 | NIE (HO PnL <= 0) |

Wzorzec jest spójny: na foldach walk-forward modele wyglądają dodatnio
(AUC ~0,56, PnL/trade > 0), ale na niezależnym holdoucie — mimo AUC
0,58-0,59 — transakcje przy progu p>=0,6 TRACĄ po kosztach (etykieta
jest binarna i nie widzi asymetrii wielkości ruchów; ranking AUC nie
przekłada się na dodatnią wartość oczekiwaną w reżimie holdoutu).
**Żaden model nie spełnia bramki promocji; wszystkie zostają
w statusie observation. Przewaga ML NIE została potwierdzona.**

### Strategie cenowe — holdout (od 2026-07-10 15:00 UTC, 3945 świec/symbol,
BTC/ETH/SOL, wariant środkowy idx=4, backtest.run_backtest po kosztach)

Benchmarki NETTO na tym samym oknie (rynek spadkowy): B&H BTC -29,86%,
ETH -17,49%, SOL -25,97%; portfel równoważony (EW) -24,60%;
SMA(10/30) BTC -17,01%; gotówka 0,00%.

| rodzina | śr. stopa zwrotu (3 symbole) | transakcji łącznie | werdykt |
|---|---|---|---|
| MOM | -6,91% | 302 | strata; mniej niż B&H/EW/SMA |
| TRD | -7,21% | 186 | strata; mniej niż B&H/EW/SMA |
| MRV | -21,42% | 602 | strata, najsłabsza z badanych |
| BRK | -5,39% | 222 | strata; najmniej zła, wciąż < gotówki |
| DPM | -13,90% | 732 | strata |

Wniosek uczciwy: **rzeczywistej przewagi nie potwierdzono.** Wszystkie
badane strategie straciły na holdoucie po kosztach; najlepszym
"benchmarkiem" była gotówka (0%). MOM/TRD/BRK straciły MNIEJ niż
benchmarki długie (B&H/EW/SMA) — to efekt mniejszej ekspozycji
w spadkowym rynku, a nie dodatnia przewaga: żaden wynik nie jest > 0.
Ograniczenia: badano rodziny obliczalne z samych cen (MOM/TRD/MRV/BRK/
DPM); WHL/CPY/NWS wymagają kontekstu spoza cen, MLX championa ML
(którego brak), HYB głosuje podstrategiami — poza tym testem.
Parametrów ani kryteriów NIE dostrajano pod wynik.
Surowe wyniki: data/history/edge_ml.json i edge_strategies.json
(niecommitowane, katalog data/).

# ML_VALIDATION — Audyt v5 (2026-12-22): ścieżki promocji fail-closed + przeliczenie

## Poprawki ścieżek promocji (szczegóły: BUG_TRACKER sekcja v5)

- **Rollback (V5-P0-ML-1):** wcześniej dowolny model `retired` — także
  odrzucony kandydat, który nigdy nie był championem — wracał przez
  rollback na championa (odtworzono: AUC 0,40, −1%/trade). Po poprawce
  rollback wymaga (i) udokumentowanej wcześniejszej promocji (tabela
  `ml_promotion_history`, audit_log `ml_promotion`, flaga `was_champion`)
  oraz (ii) ponownej walidacji bramką na bieżących danych; wyjątek
  walidacji = odrzucenie.
- **Awaria holdoutu (V5-P0-ML-2):** wcześniej wyjątek `evaluate_holdout`
  był połykany, a promocja korzystała z fallbacku na walk-forward.
  Po poprawce: fail-closed — błąd/None holdoutu blokuje promocję,
  metryki bramki pochodzą wyłącznie z holdoutu, błąd jest raportowany.
- Kryteria bramki bez zmian (≥10 transakcji OOS, AUC OOS ≥ 0,52,
  PnL/trade > 0 po kosztach).

## Przeliczenie na kodzie v5 (verify_edge_v5.py; dane i koszty jak w v4)

Surowe wyniki + konfiguracja + sumy kontrolne SHA-256 danych wejściowych:
`results/audit_v5/edge_results_v5.json`, `run_config_v5.json`,
`input_checksums.sha256` (commitowane w repo — audytor może odtworzyć 1:1).

| model | AUC WF | PnL/trade WF | AUC holdout | PnL/trade holdout | transakcji HO | bramka |
|---|---|---|---|---|---|---|
| logreg | 0,5624 | +0,4888% | 0,5814 | −0,6201% | 113 | NIE |
| random_forest | 0,5616 | +0,4096% | 0,5890 | −0,2821% | 28 | NIE |
| grad_boost | 0,5592 | +0,2553% | 0,5868 | −0,5255% | 67 | NIE |

Wartości holdoutu identyczne z niezależnym audytem ChatGPT. Wniosek bez
zmian względem v4: **żaden model nie ma potwierdzonej przewagi po kosztach
na niezależnych danych; wszystkie pozostają w `observation`.** Strategie
cenowe po poprawkach backtestu (metryki/koszty/sizing): MOM −3,39%,
TRD −3,54%, BRK −2,63%, DPM −7,10%, MRV −11,30% średniego zwrotu na
holdoucie — wszystkie ujemne; benchmarki netto B&H BTC −29,86%,
EW −24,60%, gotówka 0%.
