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
