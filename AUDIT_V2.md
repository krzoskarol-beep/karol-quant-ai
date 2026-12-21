# AUDYT v2 — KAROL QUANT AI (paper trading only)

Data: 2026-12-21. Gałąź: `audit-fixes`. Punkt startu: 487dc6b (252 testy zielone).
Zakres: niezależny audyt finansowy/ML/infrastruktury z programem naprawczym.
System NIE ma i nie może mieć możliwości składania realnych zleceń — wszystkie
wykonania są symulowane na danych publicznych.

## DOC-1: stan dokumentów vs repozytorium (ustalenie wstępne)

FINAL_VERIFICATION.md i STATUS.md twierdziły, że zdalny HEAD to f1cfcea2
(Etap 9), a etapy 10–13 są nieopublikowane z powodu GitHub API 403.
STAN FAKTYCZNY (zweryfikowany `git log` na klonie): f1cfcea2 jest przodkiem
HEAD 487dc6b; HEAD zawiera etapy 1–13 (commit 8c38b56) oraz commity
audit-snapshot. Dokumenty były nieaktualne już w punkcie startu audytu v2.
Niniejszy dokument i FINAL_VERIFICATION_V2.md zastępują je jako źródło prawdy.

## Wynik audytu — najważniejsze ustalenia

Przy 252 zielonych testach wykryto 5 błędów krytycznych (P0) w ścieżce
wykonania i wyceny, z których najgroźniejszy — OVERSELL przez order book —
pozwalał księgować fikcyjną gotówkę (sprzedaż 2 BTC przy 1 BTC posiadanej).
Wszystkie P0 i P1 z listy audytu zostały naprawione i pokryte testami
odtwarzającymi (test pada przed poprawką, przechodzi po). Szczegóły:
BUG_TRACKER.md. Walidacja finansowa: FINANCIAL_VALIDATION.md. ML:
ML_VALIDATION.md. Wydajność: PERFORMANCE_REPORT.md.

## Zmiany strukturalne wprowadzone przez audyt v2

1. broker.py — twarde zabezpieczenia w execute(): limit sprzedaży do
   posiadanej ilości (też przez order book i przy realizacjach częściowych),
   centralny Emergency Stop (risk_state.global_stop), centralny cooldown,
   brak cichego fallbacku wykonania.
2. config.EXECUTION_MODE — jawny tryb wykonania: "orderbook" (domyślny)
   albo "legacy" (tylko jawnie, przez env QUANT_EXECUTION_MODE); realizacje
   legacy oznaczane w bazie.
3. data_quality.py — centralna walidacja świeżości i poprawności cen oraz
   książek zleceń (timestamp, źródło, TTL, status jakości).
4. copy_trading.py — awaria źródła ≠ zamknięcie pozycji; zagregowany limit
   ekspozycji 25% equity na aktywo.
5. ml_engine.py — walk-forward po czasie rzeczywistym z purge i embargo
   czasowym, kalibracja chronologiczna, niezależny holdout (patrz
   ML_VALIDATION.md). Historyczne metryki modeli sprzed poprawki są
   niewiarygodne (leakage) i nie wolno ich używać.
6. ledger.py — księga FIFO: realized PnL, PnL per pozycja, turnover.
7. benchmarks.py — benchmarki Buy&Hold / BTC / equal-weight / gotówka /
   SMA-baseline na tych samych danych.
8. evolution.compute_stats — komplet metryk netto: Calmar, win rate,
   expectancy z CI95, turnover, liczba niezależnych transakcji.
9. api.py / dashboard.py — wartości finansowe wyłącznie z kompletnych wycen;
   status jakości danych i tryb wykonania widoczne w API i na dashboardzie.

## Weryfikacja modułów (P2-21)

- whale tracking: prawdziwe API publiczne (mempool.space, blockchain.info,
  blockchair); zdarzenia ze źródłem, tx_id i czasami; brak danych = brak
  zdarzeń (zero generowania).
- news: prawdziwe feedy RSS (CoinDesk, Cointelegraph, Federal Reserve, SEC).
- copy trading: Hyperliquid (publiczne API) + pliki lokalne użytkownika;
  po poprawce P0-6 awarie oznaczane jako błąd, nie jako zamknięcia.
- sentyment/manipulacja/trendy: liczone z rzeczywistych danych rynkowych
  (świece, depth, funding) w analytics.py.
- aktywność polityków: BRAK dedykowanego modułu — w systemie nie istnieje
  (copy trading dotyczy traderów Hyperliquid, nie polityków). Luka względem
  specyfikacji odnotowana jako P2-GAP-1; nie jest to błąd istniejącego kodu.

## Decyzje AI (P2-22)

Każda decyzja ma trwały decision_id (tabela decisions: akcja, confidence,
evidence JSON, source, ts). Wyniki decyzji są ewaluowane po fakcie
(counterfactual.evaluate_due, agents.evaluate_votes). Wersja modelu ML jest
częścią rekordu modelu (ml_models: wersja, metryki, status champion/challenger).

## Higiena repo (P3-26)

- audit-snapshot/: 95 plików, ~136 MB (dumpy SQL baz, modele ML, logi) —
  celowy snapshot dowodowy dla audytu zewnętrznego, śledzony w Git.
  Rekomendacja: przenieść do archiwum poza repo (Git LFS / osobny bucket)
  przy najbliższej okazji; NIE usuwano (dane użytkownika, zakaz przepisywania
  historii bez osobnej zgody).
- Skan sekretów po nazwach plików i wzorcach w kodzie: brak twardo wpisanych
  kluczy API; jedyny plik to .env.example (szablon).
- .gitignore rozszerzony o artefakty runtime (*.db*, .coverage, reports/,
  logi), żeby zapobiec przypadkowym commitom danych roboczych.

## Ograniczenia środowiska audytu

- Brak Dockera w VM: Dockerfile/docker-compose zweryfikowane statycznie,
  build do potwierdzenia na hoście z Dockerem.
- GitHub CLI bez uprawnienia Workflows: CI (plik .github/workflows/ci.yml
  istnieje) nie zostało uruchomione z VM; jeden run CI z 21.12 zakończył się
  błędem (e-mail GitHub). Lokalny odpowiednik CI = pełna regresja pytest
  w klonie roboczym i w cleanroomie (wyniki w FINAL_VERIFICATION_V2.md).
- Push do GitHuba realizowany przez zatwierdzony kanał MCP push-files
  (git push HTTPS bez poświadczeń w VM).
