# AUDYT V3 — KAROL QUANT AI (gałąź audit-fixes, 2026-12-21)

Punkt startu: zdalny HEAD `61c0998` (v2) + commit dokumentacyjny v2
(zdalnie `8ee4b17`). Audyt v3 wywołał niezależny audyt ChatGPT wersji
61c0998: potwierdził 317 zielonych testów i ~93% pokrycia modułów
krytycznych, ale wykrył kolejne błędy P0 — głównie klasę „testy w trybie
legacy maskują błędy domyślnej konfiguracji orderbook".

Metoda jak w v2: reprodukcja → test padający → naprawa przyczyny → test
zielony → pełna regresja → commit + push. Zero przywróconego fallbacku
legacy, zero osłabionych asercji.

## Wynik w skrócie

- Wszystkie 6 punktów P0 z audytu ChatGPT naprawione i udowodnione
  testami (przed: padające, po: zielone).
- Suita testów działa teraz w DOMYŚLNEJ konfiguracji orderbook
  (conftest nie wymusza legacy); zestaw legacy jest osobny i jawny.
- Zbudowany brakujący moduł polityków (P2-GAP-1 z v2) na bezpłatnych,
  publicznych źródłach, z wymuszonym point-in-time po `disclosed_at`.
- Dockerfile wieloetapowy z buildem frontendu React.
- Zimny start: równoległe pobieranie danych (rekomendacja nr 1 z
  PERFORMANCE_REPORT v2) — część sieciowa ~7× szybciej w pomiarze
  porównawczym; separacja treningu ML świadomie niewdrożona (zmieniałaby
  semantykę cyklu — decyzje tego samego cyklu używają świeżego championa).

## P0-1 Integracja orderbook

Przyczyna: ścieżki wywołujące `broker.execute()` bez `book`
(copy_trading BUY/SELL, Capital Protection w run_cycle i run_stream,
trailing stop w brokerze, loss-limit w portfolios) były w domyślnym
trybie orderbook odrzucane — a suita testów tego nie widziała, bo
conftest wymuszał legacy.

Poprawka: centralny provider książki w brokerze (`set_book_provider`,
domyślnie `execution_engine.fetch_book`); przy braku jawnej książki
broker pobiera świeżą książkę PRZED transakcją (sieć nie trzyma blokady
SQLite), a odrzucenie zapada wewnątrz transakcji. Brak książki albo
błąd providera = REJECTED z powodem, nigdy fallback legacy.
`BookSync.top()` zwraca teraz `ts` ostatniej aktualizacji.
Capital Protection zgłasza zamknięcie dopiero po faktycznych fillach
(helper `close_all_for_protection`: closed/partial/failed).

## P0-2 Centralny limit ekspozycji

Przyczyna: broker nie egzekwował `max_position_pct` — przyjął zakup BTC
za 60 000 USD przy kapitale 100 000 USD i limicie 25%.
Poprawka: w `execute()`, wewnątrz BEGIN IMMEDIATE, BUY jest przycinany
do allowance = limit × equity_ref − bieżąca wartość symbolu
(equity_ref: ostatnia kompletna wycena albo cash + koszt pozycji);
poniżej minimum zlecenia = reject „limit ekspozycji".

## P0-3 Data quality — timestamp książki

Przyczyna: `plan_fills` walidował książkę bez `require_timestamp`,
więc książka z `ts=0` albo bez ts przechodziła jako `ok_no_timestamp`.
Poprawka: `plan_fills` wymaga poprawnego, świeżego timestampu
(`require_timestamp=True`); testy zaktualizowane do kontrolowanych,
świeżych timestampów.

## P0-4 Copy trading — pusta odpowiedź Hyperliquid

Przyczyna: `data.get("assetPositions", [])` traktował odpowiedź `{}`
jako potwierdzone zero pozycji (zamknięcie). Poprawka: brak klucza
`assetPositions` = odpowiedź niewiarygodna (ValueError → snapshot ERROR
→ brak sprzedaży); jawne `[]` nadal jest potwierdzonym zerem. Test
utrwalający błąd przepisany.

## P0-5 ML leakage przez luki w danych

Przyczyna: etykiety `shift(-horizon)` liczone WIERSZOWO — po luce
w danych etykieta próbki sprzed luki sięgała cen po luce. Reprodukcja
audytu: usunięcie 12 h świec ETH przed początkiem foldu testowego T
i zmiana cen ETH T..T+3h ×5 zmieniała 4 etykiety treningowe.
Poprawka: etykieta ma rzeczywisty `label_end_ts` (świeca docelowa
o ts == t + horizon × interwał); próbka bez świecy docelowej jest
odrzucana; purge/embargo liczone od `label_end_ts` (także w kalibracji);
zwroty PnL liczone czasowo. Po poprawce reprodukcja nie zmienia żadnej
etykiety, a 4 próbki przecinające lukę są odrzucane.

## P0-6 Emergency Stop fail-open

Przyczyna: `global_stop_active()` zwracał False przy błędzie odczytu
i uszkodzonym JSON — zakup przechodził przy uszkodzonym stanie STOP.
Poprawka: fail-closed — uszkodzony JSON / nie-dict / brak klucza
`active` / błąd odczytu = STOP aktywny (blokada); brak wiersza = brak
stopu. Analogicznie fail-closed dla cooldownu (tabela zawsze istnieje
po init_db, więc wyjątek oznacza realny problem z bazą).

## P8 Bramka promocji ML

Pierwszy model nie awansuje już automatycznie. Awans (także pierwszego
modelu) wymaga łącznie: ≥10 transakcji OOS, AUC OOS ≥ 0,52 oraz
PnL/transakcję > 0 po kosztach na niezależnych danych; przy championie
dodatkowo lepszy PnL bez regresji AUC > 0,01. Niespełnienie = status
`observation` z powodem. Przeliczenie na danych rzeczywistych z repo
(snapshot, 505 świec 1h × 8 symboli): ŻADEN bieżący model nie spełnia
bramki — wszystkie pozostałyby w obserwacji (szczegóły: ML_VALIDATION.md,
sekcja v3).

## P7 Docker

Dockerfile wieloetapowy: `node:20-slim` buduje frontend (Vite → dist),
etap python kopiuje `frontend/dist` w miejsce, którego oczekuje
`api.py` (`FRONTEND_DIST`). Zweryfikowano: testy statyczne +
lokalny build frontendu w VM + FastAPI TestClient (GET / i /assets 200).
`docker build` wymaga hosta z Dockerem (w VM niedostępny) — ograniczenie
udokumentowane.

## P9 Testy integracyjne

- conftest: domyślny tryb orderbook + deterministyczny syntetyczny
  provider książki (świeży ts, głęboka książka); fixture `conn_legacy`
  tylko dla testów modelu legacy.
- Osobny przebieg legacy (testy brokera/wykonania): 39 passed.
- Nowy E2E (test_auditv3_e2e.py): dane → decyzja → wykonanie orderbook
  → asercje liczbowe gotówki/pozycji → trailing stop zamyka pozycję →
  reconcile z ledgerem → restart na tej samej bazie plikowej →
  stan odtworzony identycznie.

## P10 Dokończenie

- Moduł polityków: zbudowany (patrz AUDIT_V3_INFRA.md). Źródła:
  buckety House/Senate Stock Watcher S3 zwracają obecnie 403; działające
  bezpłatne źródło to publiczny mirror ujawnien PTR House Clerk
  (Congress Trading Monitor) — 2933 transakcje zapisane w teście na żywo.
  Sygnał liczony wyłącznie po `disclosed_at <= as_of`.
- Zimny start: równoległe pobieranie świec/ksiąg/kontekstu
  (ThreadPoolExecutor ≤ 8, deterministyczna kolejność, izolacja błędów
  per symbol). Pomiar porównawczy (mockowana latencja 0,30 s/wywołanie):
  część sieciowa cyklu 11,42 s → 1,58 s (~7×). Pełny zimny start
  end-to-end na żywej sieci nadal zależy od limitów API i treningu ML.
- 112 portfeli: zweryfikowane regresją (test_auditv2_p3_portfolios +
  suita) na zintegrowanym kodzie v3.
- Soak test: bieg v2 zakończył się na iteracji 6 (0 błędów) — proces nie
  żył przy starcie v3; uruchomiono nowy 24-godzinny soak na kodzie v3
  (tryb legacy jawnie wybrany do testu niezmienników księgowych, jak
  w v2; ścieżka orderbook jest pokryta testami jednostkowymi i E2E).
  Status: FINAL_VERIFICATION_V3.md.

Szczegółowa tabela błędów: BUG_TRACKER.md (sekcja v3).
Weryfikacja końcowa: FINAL_VERIFICATION_V3.md.
