# WALIDACJA ML — Audyt v2 (2026-12-21), P0-8 / P2-16 / P2-20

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
