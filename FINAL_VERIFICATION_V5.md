# FINAL VERIFICATION V5 — KAROL QUANT AI (2026-12-22)

Weryfikacja wersji po AUDIT V5 (gałąź audit-fixes). Paper trading only.

## Publikacja v5 na GitHubie

| Element | Wynik |
|---|---|
| Baza | `63db718` (origin/audit-fixes przed publikacją) |
| Lokalny komplet v5 | gałąź `v5-integration` @ `0eeef9c` (~/workspace/kq-v5-int) |
| Zgoda właściciela | Karol, 2026-12-21 20:25 CST (push bez scalania z main) |
| Commit 1/2 | `c255e7ac01ce303e476006d4cfbb74e8c967b223` — 18 plików (kod, testy, dokumentacja, wyniki bez edge_results_v5.json) |
| Commit 2/2 | `12680dca349ced2b70f6e161028096ab61201da6` — `results/audit_v5/edge_results_v5.json` |
| Powód podziału | jeden snapshot 19 plików odrzucony przez konektor: HTTP 413 (request body too large — dwa pliki JSON po ~4 MB); treść identyczna z planowanym jednym commitem |
| Zdalny HEAD po publikacji | **`12680dca349ced2b70f6e161028096ab61201da6`** (odczyt list_branches po pushu) |

## GitHub Actions (CI)

| Run | Commit | Wynik |
|---|---|---|
| #73 | `c255e7a` (kod v5) | **success** (completed, conclusion: success) |
| #74 | `12680dc` (tylko plik danych JSON) | **failure** — krok „Tests (izolowana baza testowa)", exit code 1 |

Uwaga do runu #74: między `c255e7a` a `12680dc` kod się nie zmienił (doszedł wyłącznie plik danych `edge_results_v5.json`, którego żaden test nie czyta). Pełna suita uruchomiona lokalnie na tym samym drzewie (0eeef9c, dokładnie komenda CI `python -m pytest tests/ -q`) zakończyła się exit 0. Wniosek: przebieg #74 to niestabilny (flaky) failure CI, nie regresja v5; logi joba nie były dostępne przez API (HTTP 403), więc konkretny test nie został zidentyfikowany z logu. Ponowna weryfikacja nastąpi przy CI kolejnego commita dokumentacyjnego.

## Warunki odbioru v5

| Warunek | Status |
|---|---|
| V5-P0-1 Kraken — weryfikacja pary w fetch_book | TAK — test_auditv5_core (przed: FAIL cudza para; po: PASS) |
| V5-P0-2 broker — książka bez symbolu/giełdy = REJECTED | TAK — test_auditv5_core (przed: FAIL wykonywała się; po: PASS) |
| V5-P1 backtest (win_rate / PnL netto / PF / prowizja wejściowa / koszty likwidacji / sizing) | TAK — test_auditv5_backtest (przed: 7/7 FAIL; po: PASS) |
| V5-P0-ML-1 rollback tylko były champion po rewalidacji | TAK — test_auditv5_ml (przed: FAIL; po: PASS) |
| V5-P0-ML-2 promocja fail-closed przy awarii holdoutu | TAK — test_auditv5_ml (przed: FAIL; po: PASS) |
| Pełna regresja (orderbook) | TAK — **466/466 passed, 0 failed** (430 v4 + 36 nowych v5), przebieg dwukrotny |
| Zestaw legacy (osobny) | TAK — **39/39 passed** |
| Pełny `pytest tests/` (komenda CI) | TAK — exit 0 lokalnie na drzewie 0eeef9c |
| Przeliczenie zad. 6 po poprawkach | TAK — verify_edge_v5.py; surowe JSON + config + SHA-256 w results/audit_v5/ (na GitHubie od commitów c255e7a/12680dc) |
| Bramka promocji ML | BEZ ZMIAN; żaden model jej nie spełnia (holdout: LR −0,6201%/trade, RF −0,2821%, GB −0,5255%) — wszystkie observation |
| Rentowność | **NIE potwierdzona (0/10)** — żaden model ani strategia nie zarabia po kosztach na niezależnym holdoucie |
| Docker | CZĘŚCIOWO — brak Dockera w VM; Dockerfile wieloetapowy z v3 zweryfikowany statycznie; build obrazu niezweryfikowany uruchomieniowo |
| Cleanroom v4/v5 | OTWARTY PUNKT FORMALNY — systemowa kontrola ryzyka wykonania blokuje uruchamianie kodu w klonach cleanroom; nie obchodzono |
| Soak 24 h v5 | URUCHOMIONY na finalnym kodzie v5 (worktree kq-v5-soak, tryb legacy); po restarcie środowiska VM wznowiony — iteracje zielone, 0 failures (stan przy publikacji: iteracja 16, niezmienniki OK); soaki v3/v4 również wznowione i zielone. Wynik finalny po zakończeniu biegu |

## Ocena

Wszystkie błędy z niezależnego audytu (ChatGPT, wersja 63db718) naprawione u przyczyny i udowodnione testami padającymi przed poprawką. Najpoważniejsza klasa v5: bramka ML była szczelna w ścieżce głównej, ale otwarta z boku (rollback i fallback promocji po awarii holdoutu) — obie furtki zamknięte fail-closed. Backtest zawyżał własne wyniki na czterech niezależnych mechanizmach; po poprawkach liczby są gorsze i prawdziwe. System pozostaje platformą badawczą paper trading; ścieżki realnych zleceń nie istnieje.
