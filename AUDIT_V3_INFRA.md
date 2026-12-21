# AUDYT V3 — strumień INFRA/MODUŁY (gałąź v3-infra)

Data: 2026-12-21. Metoda: test reprodukcyjny przed poprawką -> naprawa ->
test po. Paper trading only. Bez pushowania (integracja: koordynator).

## 1. [P7] Dockerfile — frontend w obrazie

Problem: stary Dockerfile kopiował tylko `*.py`, `tests/`, `deploy/` —
zbudowany frontend (React+Vite) nie trafiał do obrazu, a `api.py`
serwuje UI z `frontend/dist` (`FRONTEND_DIST`, mount `/assets`).

Naprawa: build wieloetapowy.
- Etap 1 `node:20-slim AS frontend-build`: `npm ci` (na samym
  package.json+package-lock), `COPY frontend/`, `npm run build`.
  vite.config.ts: `outDir: "dist"`, `assetsDir: "assets"`.
- Etap 2 `python:3.12-slim` jak dotąd +
  `COPY --from=frontend-build /frontend/dist ./frontend/dist`
  (WORKDIR /app — dokładnie `api.FRONTEND_DIST`).
- Dodano `.dockerignore` (m.in. frontend/node_modules, frontend/dist —
  dist buduje etap 1, nie kontekst).
- docker-compose.yml: usługi bez zmian semantycznych (cycle = pętla
  run_cycle, api = api.py + dashboard UI z frontend/dist, stream =
  run_stream; port 8787) + komentarz wyjaśniający. Osobnej usługi
  "dashboard" nie ma i nie potrzeba: dashboard.py to generator pliku,
  a UI serwuje api.

Weryfikacja (Docker w VM NIEDOSTĘPNY — `docker build` wymaga hosta
z Dockerem):
- statycznie: tests/test_auditv3_docker.py (etapy, kolejność,
  spójność ścieżki COPY z api.FRONTEND_DIST, usługi compose);
- lokalny odpowiednik buildu: node v24.22.1/npm 10.9.4 w VM:
  `npm ci` OK, `npm run build` OK (1,63 s) -> `frontend/dist/index.html`
  (0,41 kB) + `dist/assets/index-*.js` (152,67 kB) i `*.css` (2,11 kB);
- serwowanie: FastAPI TestClient na lokalnym buildzie: `GET /` -> 200
  (React root), `GET /assets/<js>` -> 200 (152713 B).
- NIE zweryfikowano: samego `docker build`/`docker compose up`
  (brak Dockera w VM) — do potwierdzenia na hoście docelowym.

## 2. [P10] Moduł polityków — politicians.py (luka P2-GAP-1)

Nowy moduł + migracja db nr 6 (`politician_trades`, UNIQUE na kluczu
naturalnym, indeks po disclosed_at) + rejestracja w run_cycle (blok 3d:
throttle 6 h jak copy_trading, flaga QUANT_POLITICIANS_ENABLED=0,
try/except — awaria źródła nie wywraca cyklu; agregat trafia do
context["politicians"] jako kontekst makro, NIE sygnał krypto).

Źródła (weryfikacja na żywo 2026-12-21):
- House Stock Watcher S3 (all_transactions.json): HTTP 403 — bucket
  niedostępny. Schemat obsługiwany; źródło samo wróci, gdy bucket
  będzie publiczny.
- Senate Stock Watcher S3 (analogiczny URL): HTTP 403.
- Congress Trading Monitor (GitHub raw, eksport z oficjalnych PTR
  House Clerk, rekordy mają doc_url do PDF clerk): HTTP 200 —
  działa; test na żywo: fetch_and_store zapisał 2933 transakcje
  (3011 znormalizowanych rekordów; duplikaty między źródłami kasuje
  UNIQUE), statusy per źródło jawne (S3 x2 = error, mirror = ok).
- Indeks PTR House Clerk ({rok}FD.xml): HTTP 200, 531 zgłoszeń PTR
  w bieżącym roku — używany jako diagnostyka (metadane zgłoszeń;
  transakcji z samego indeksu się NIE wymyśla).

POINT-IN-TIME: sygnał (aggregate_activity / signal_for_ticker) filtruje
w SQL wyłącznie po `disclosed_at <= as_of` (i disclosed_at w oknie
N dni). transaction_date nigdy nie jest czasem dostępności.
Testy tests/test_auditv3_politicians.py (6): idempotencja zapisu,
point-in-time (transakcja z transaction_date przed as_of, lecz
disclosed_at po as_of — niewidoczna), błąd HTTP -> status błędu +
stare dane zachowane, agregacja tylko ujawnionych, normalizacja
schematu mirror, istnienie tabeli po migracji.

Ograniczenia: kwoty = przedziały PTR; daty dzienne (północ UTC);
tickery = akcje USA, brak mapowania na symbole krypto (świadomie).

## 3. [P10] Zimny start — równoległe pobieranie (rekomendacja nr 1)

Wdrożono: ThreadPoolExecutor (max 8 wątków), executor.map =
deterministyczna kolejność wejściowa, zapis SQLite sekwencyjnie
w wątku głównym, błąd per symbol izolowany (jak dotąd: fallback
do cache / book=None / depth={}):
- market_data.refresh_crypto (fetch per symbol równolegle),
- market_data.refresh_macro (analogicznie),
- run_cycle.fetch_all_contexts() — osobna funkcja pomocnicza
  (depth+funding+book per symbol); w main() zastępuje sekwencyjną
  pętlę sekcji 2. Diff w run_cycle ograniczony do tego + bloku 3d.

Pomiar PRZED/PO (ta sama procedura, /tmp/bench_cold.py): świeża baza
tmp, sieć zamockowana stałą latencją 0,30 s na wywołanie HTTP
(time.sleep w stubach fetch_*), te same symbole:
| pomiar | PRZED | PO | zmiana |
|---|---|---|---|
| refresh_crypto (8 symboli) | 2,41 s | 0,31 s | ~7,8x |
| refresh_macro (6 tickerów) | 1,81 s | 0,31 s | ~5,8x |
| kontekst cyklu (8 x depth+funding+book) | 7,20 s (sekwencyjnie) | 0,96 s | ~7,5x |
Suma mierzonej części sieciowej: 11,42 s -> 1,58 s. To pomiar
porównawczy części sieciowej przy sztucznej latencji, NIE pełny
zimny start end-to-end (ten zależy od realnych limitów API/proxy;
pełny cykl na żywej sieci nie był mierzony w tym strumieniu).

Rekomendacja nr 2 (osobny trening ML) — NIE wdrożona, z uzasadnieniem:
ml_engine.train_candidates() może AWANSOWAĆ challengera na championa
(zapis w ml_models), a run_cycle ZARAZ POTEM woła predict_for_symbol(),
który ładuje aktualnego championa — decyzje tego samego cyklu ZALEŻĄ
więc od świeżo wytrenowanego modelu. Wydzielenie treningu do wątku/
procesu zmieniłoby semantykę cyklu (predykcje na starym championie),
a współdzielone połączenie SQLite nie jest bezpieczne wątkowo.
Minimalna bezpieczna forma nie istnieje bez zmiany semantyki —
decyzja świadoma, do ewentualnej zmiany przez koordynatora.

## Testy
- tests/test_auditv3_politicians.py — 6 testów (przed: brak modułu,
  collection error; po: pass).
- tests/test_auditv3_parallel_fetch.py — 3 testy (kolejność,
  izolacja błędów, przyspieszenie na stubach latencji).
- tests/test_auditv3_docker.py — 2 testy statyczne.
- Regresja: test_stage6_whale, test_stage10_infra, test_stage11_api,
  test_stage12_soak_smoke + pełny zestaw tests/ — patrz raport końcowy.
