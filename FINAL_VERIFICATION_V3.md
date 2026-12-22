# FINAL VERIFICATION V3 — KAROL QUANT AI (2026-12-21)

Weryfikacja końcowa AUDYTU V3 na zintegrowanej gałęzi `audit-fixes`.
Paper trading only — w kodzie nie ma żadnej ścieżki realnych zleceń.

## Stan repozytorium

| Element | Wartość |
|---|---|
| Start v3 | 61c0998 (kod v2) + 8ee4b17 (dokumentacja v2, krok 0 v3) |
| Commity v3 | CORE 9e9d372, 50657c5; ML 695a47e; INFRA bc4af0d, 830c459; merge f5e7854, d0f0ba8 + commit dokumentacji v3 |
| HEAD po pushu v3 | patrz `git log` — push zbiorczy push-files (końcowe SHA w raporcie koordynatora) |

Krok 0 wykonany: zaległa dokumentacja v2 (commit 70cba0e, 6 plików)
wypchnięta na origin/audit-fixes; zdalny HEAD po kroku 0: `8ee4b17`
(zweryfikowano odpowiedzią push_files i `git fetch`).

## Testy

| Zestaw | Wynik |
|---|---|
| Pełna suita, konfiguracja domyślna ORDERBOOK (zintegrowane drzewo) | 365 testów zebranych, exit 0, 0 porażek (dwukrotnie) |
| Nowe testy v3 (core 21 + e2e 1 + ml 11 + politicians 6 + docker 2 + parallel 3 + przepisane) | 48 passed w plikach test_auditv3_* |
| Osobny przebieg LEGACY (stage1, stage2, p1_execution_mode, p0_broker) | 39 passed |
| Reprodukcje przed poprawkami | CORE: 17 testów v3 padało; ML: 11/11 padało (w tym dokładnie 4 zmienione etykiety w scenariuszu audytu) |

Komenda: `~/workspace/karol-quant-ai/.venv/bin/python -m pytest tests/ -q
--ignore=tests/run_final_test.py -p no:cacheprovider`
(testy oznaczone `network` pomijają się same przy braku sieci, jak w v2).

## Warunki odbioru v3

| Warunek | Status |
|---|---|
| Zero znanych nierozwiązanych P0 | TAK — V3-P0-1..6 zamknięte testami |
| Wszystkie ścieżki wykonania z świeżą książką (orderbook) | TAK — provider w brokerze; brak książki = REJECTED |
| Centralny limit ekspozycji w brokerze | TAK — reprodukcja 60 000/100 000 przycięta do ≤ 25% |
| plan_fills wymaga poprawnego timestampu | TAK |
| Copy: {} ≠ zamknięcie pozycji | TAK |
| ML: brak leakage przez luki (reprodukcja audytu) | TAK — 0 zmian etykiet, próbki przecinające lukę odrzucane |
| Emergency Stop fail-closed | TAK |
| Bramka promocji ML (brak automatycznego pierwszego championa) | TAK — żaden bieżący model nie spełnia bramki na danych rzeczywistych |
| E2E z weryfikacją liczbową i restartem | TAK — test_auditv3_e2e |
| 112 portfeli | TAK — regresja p3_portfolios + pełna suita |
| Moduł polityków (point-in-time) | TAK — disclosed_at <= as_of wymuszone w SQL i testach |
| Docker | CZĘŚCIOWO — Dockerfile wieloetapowy + build frontendu zweryfikowany lokalnie; `docker build` wymaga hosta z Dockerem |
| CI | Jak w v2: brak uprawnień Workflows; lokalny odpowiednik = pełna regresja (365, exit 0) |
| Cleanroom | TAK — domknięte w AUDIT V4 (krok 0) za zgodą Karola z 2026-12-21 17:08 CST: klon ~/workspace/karol-quant-ai-cleanroom-v3 @ 43e009a; pełna suita pytest: exit 0 (365 testów, 0 porażek); pełny cykl na czystej bazie (QUANT_DB_PATH=/tmp/cr3.db): 175,6 s, audit_all_ok=true, diagnostics_ok=true; cykl po restarcie na tej samej bazie: 11,5 s, audit_all_ok=true; stan odtworzony: 112 portfeli, 66 453 świece, 1 164 decyzje, 224 wyceny. Degradacje sieciowe jak w produkcji: Binance Futures funding/OI HTTP 451 (jawna degradacja, cykl kontynuuje) |
| Soak 24 h | URUCHOMIONY na kodzie v3 (QUANT_EXECUTION_MODE=legacy — jawny tryb symulacji do niezmienników księgowych, jak w v2); status: data/soak_status.json w klonie roboczym. Poprzedni soak v2 zakończył się na iteracji 6, 0 błędów (proces nie żył przy starcie v3) |

## Zimny start

Pomiar porównawczy części sieciowej (mockowana latencja 0,30 s na
wywołanie, ta sama procedura przed/po): 11,42 s → 1,58 s (~7×) dzięki
równoległemu pobieraniu (ThreadPoolExecutor ≤ 8). Pełny zimny start
end-to-end na żywej sieci nie był mierzony w v3 — nadal dominują go
limity publicznych API i trening ML (jak w PERFORMANCE_REPORT v2).

## Pozostałe ograniczenia

1. Docker niezweryfikowany uruchomieniowo (brak Dockera w VM).
2. Źródła Stock Watcher (House/Senate S3) zwracają 403 (stan
   2026-12-21); moduł polityków działa na publicznym mirrorze PTR
   House Clerk i sam wróci na S3, gdy buckety będą dostępne.
3. Dane rzeczywiste do walidacji ML w repo to ~21 dni świec 1h —
   za mało do wiarygodnej oceny modeli; żaden model nie jest championem.
4. Provider książki w brokerze jest wołany przed BEGIN IMMEDIATE
   (świadomie: sieć nie trzyma blokady zapisu SQLite); wszystkie
   decyzje o odrzuceniu zapadają wewnątrz transakcji.
5. Limit ekspozycji liczy wartość pozycji po cenie wykonania;
   po avg_price (z spreadem) wartość może być ~0,05% powyżej
   nominalnego limitu — efekt spreadu, nie przekroczenie limitu
   po stronie brokera.
6. Soak 24 h w toku — finalny wynik po zakończeniu biegu.
