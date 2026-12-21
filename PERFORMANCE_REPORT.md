# RAPORT WYDAJNOŚCI — Audyt v2 (2026-12-21), P3-23

## Zimny start pełnego cyklu

| Pomiar | Czas | Warunki |
|---|---|---|
| PRZED (FINAL_VERIFICATION.md) | > 900 s | pierwszy pełny cykl, kod sprzed audytu v2 |
| PO (cleanroom, 2026-12-21) | 1030 s (cycle_seconds z run_cycle) | świeży klon z GitHuba, baza seedowana 3200 świec + żywy refresh sieciowy, VM 1,5 współdzielonego CPU, równolegle działający soak test v2 (kontencja CPU) |

Werdykt uczciwy: brak poprawy czasu cyklu end-to-end w tym środowisku —
i nie jest to regresja kodu audytu. Profilowanie pokazuje, że czas cyklu
NIE jest zdominowany przez logikę decyzyjną/księgową (tę audyt naprawiał),
tylko przez dwa czynniki zewnętrzne:

1. Sieciowy backfill świec przy starcie (refresh_crypto/refresh_macro +
   universe/whale/copy refresh) — minuty przy limitach API i proxy.
2. Trening ML kandydatów (walk-forward × 4 modele) — zmierzony sam
   walk_forward_pnl GradientBoosting na 901 świecach/symbol: 19,6 s;
   komplet kandydatów to minuty CPU.

## Pętla decyzyjna (rdzeń obliczeniowy) — pomiar pośredni

Soak test v2 (pełny przebieg decyzji portfeli głównych i labu na danych
syntetycznych, bez sieci): pierwsza iteracja ≈ 31 s łącznie ze startem
procesu; kolejne iteracje w rytmie 300 s (interval) bez błędów
niezmienników. Rdzeń jest szybki; wąskim gardłem jest I/O sieciowe
i trening ML.

## Co już działa na korzyść wydajności (stan zastany + zachowany)

- Dane pobierane raz per cykl i współdzielone przez wszystkie portfele
  (run_cycle: jeden refresh, 112 portfeli na tych samych danych).
- Trening ML z throttlem (tylko przy nowych danych) i cache modeli.
- Świece przyrostowo (refresh od ostatniej zapisanej), nie pełny backfill
  przy każdym cyklu — backfill dotyczy tylko zimnego startu.

## Rekomendacje (poza zakresem naprawczym v2, wg priorytetów zadania)

1. Równoległe pobieranie świec/ksiąg per symbol (obecnie sekwencyjne) —
   największa dźwignia na zimny start.
2. Osobny proces/wątek treningu ML, żeby nie blokował cyklu decyzyjnego.
3. Cache książek zleceń z krótkim TTL zamiast pobierania per cykl od zera
   (zgodnie z mechanizmem jakości P0-2: TTL książki 60 s).

## Środowisko pomiaru

VM Muse: 1,5 współdzielonego CPU, 6 GB RAM — wyniki nie przenoszą się
1:1 na docelowy host. Docker niedostępny w VM (brak pomiaru kontenerowego).
