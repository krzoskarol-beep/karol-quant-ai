# ZIMNY START V4 — POMIAR NA DANYCH RZECZYWISTYCH (INFRA, 2026-12-21)

Pomiar RZECZYWISTY (nie syntetyczny): pełny `run_cycle.main()` na CZYSTEJ
bazie (`QUANT_DB_PATH=/tmp/kq-v4-cold/quant.db`, baza nie istniała przed
startem), worktree `kq-v4-infra`, gałąź `v4-infra`, żywa sieć publiczna VM,
bez kluczy API (paper trading). Czasy faz: wrapper pomiarowy w /tmp
(monkeypatch liczący czas wywołań kluczowych funkcji; kod aplikacji bez
zmian pomiarowych). Uwaga: proces wczytał moduły przed edycjami red-team
V4-INFRA-5/6/7 z tego samego dnia — poprawki te nie zmieniają ścieżek
sieciowych ani treningu ML, a ich koszt (filtrowanie dict / dwa warunki)
jest pomijalny; pomiar dotyczy więc reprezentatywnie kodu v4-infra.

## Wynik całkowity

- **Czas całkowity cyklu: 435,3 s** (`cycle_seconds` w raporcie JSON cyklu
  = 435,3; wrapper zewnętrzny zgodny), rc=0, `audit_all_ok=true`,
  `diagnostics_ok=true`.
- Baza po cyklu: 112 portfeli, 66 475 świec, 582 decyzje, 0 zleceń
  (żaden sygnał nie przeszedł do wykonania w tym cyklu — main_ops puste,
  lab_ops=0, copy_ops=[]; to wynik danych/sygnałów, nie błąd: audytor OK).
- Porównanie historyczne: v2 cleanroom ~1030 s → **v4: 435,3 s (~2,4×
  szybciej)**, przy czym v4 robi WIĘCEJ pracy niż pomiar v2 (pełny trening
  ML engine, universe 100 symboli, equities, politycy). Pomiar syntetyczny
  v3 (mockowana latencja, tylko część sieciowa): 11,42→1,58 s — nie jest
  porównywalny z pomiarem rzeczywistym end-to-end; część sieciowa danych
  krypto w v4 rzeczywista: 4,0 s.

## Czasy per faza (rzeczywiste)

| Faza | Czas | Wywołania | Uwagi |
|---|---|---|---|
| ML engine — trening kandydatów | 234,4 s | 1 | dominujący koszt zimnego startu (54%) |
| Copy refresh (Hyperliquid + EDGAR) | 88,5 s | 1 | leaderboard 48 396 wierszy |
| Universe refresh (top100 par) | 70,1 s | 1 | 100 symboli, 50 000 świec, 0 błędów |
| Equities refresh | 12,6 s | 1 | 33/33 OK |
| Whale refresh | 6,8 s | 1 | 39 zdarzeń, 36 nowych |
| Dane krypto (Binance klines) | 4,0 s | 1 | równolegle (v3 P10) |
| Politycy refresh | 3,6 s | 1 | 2 933 nowe transakcje |
| Kontekst (depth/funding/książki) | 3,1 s | 1 | równolegle; funding pada (451) |
| News RSS | 2,8 s | 1 | 90 pozycji |
| Decyzje portfeli (main+lab) | 1,6 s | 111 | 11 głównych + 100 lab |
| Dane makro (Yahoo) | 1,4 s | 1 | działa w cyklu (patrz niżej) |
| CoinGecko stablecoin share | 0,7 s | 1 | OK |
| Prosty model ML (strategies) | 0,3 s | 1 | |
| Audytor | 0,1 s | 1 | all_ok |
| Predykcje ML per symbol | ~0,0 s | 8 | champion w obserwacji (brak promocji) |

Suma faz mierzonych ≈ 430 s; reszta (~5 s) to analizy/konsensus agentów
i zapis końcowy.

## Które źródła DZIAŁAŁY (rzeczywisty pomiar)

- Binance Spot (data-api.binance.vision): klines 8 symboli, depth,
  książki zleceń, exchangeInfo/universe — OK.
- Binance książki przez execution_engine — OK (kontekst 3,1 s).
- Yahoo Finance: OK w cyklu — świece makro zapisane (^GSPC/^IXIC/^VIX/
  GC=F/CL=F po ~500). Uwaga: pojedynczy curl testowy bez nagłówków
  aplikacji dostał chwilowe 429; aplikacja (sesja z UA) przeszła.
- CoinGecko: global + stablecoin share — OK.
- Hyperliquid: leaderboard OK (48 396 wierszy, ranking 100), pozycje OK.
- SEC EDGAR: Form 4 +27 transakcji, 13F +60 — OK.
- Politycy (mirror PTR House Clerk): OK, +2 933 transakcje.
- Whale: mempool.space OK, ethereum-rpc.publicnode.com OK (ETH +
  stablecoiny), blockchair OK.
- News RSS: OK, 90 pozycji, sentyment zagregowany.

## Które źródła NIE działały (i jak system zareagował)

- **Binance Futures (fapi.binance.com): HTTP 451** dla WSZYSTKICH 8
  symboli × (premiumIndex funding + openInterest) — geoblokada.
  Skutek: `funding_rate=None`, `open_interest=None` w kontekście;
  cykl kontynuuje bez funding (degradacja jawna w `market_data.stats()`
  errors), decyzje zapadają bez tego sygnału.
- **House Stock Watcher (S3): HTTP 403** — status `unavailable`, 0 danych,
  bez generowania zastępczych (uczciwy status w copy refresh).
- **Solana RPC (api.mainnet-beta.solana.com): HTTP 429** — tylko kanał
  SOL whale w statusie error; pozostałe kanały whale OK.
- **Binance WebSocket (stream)**: handshake 451 (restricted location) —
  smoke `run_stream.py` (25 s): usługa startuje, ponawia z backoffem
  1/2/4/8 s, nie pada. Fallback REST należy do toru stream (poza zakresem).

## Wnioski

1. Zimny start rzeczywisty to 435,3 s, z czego 54% to trening ML engine
   i 20% copy refresh (EDGAR ma własne opóźnienia grzecznościowe) —
   sieć krypto to tylko ~8 s łącznie. Dalsza optymalizacja ma sens
   wyłącznie po stronie ML (osobny proces/trening przyrostowy), nie sieci.
2. Blokady 451/403/429 degradują pojedyncze sygnały, nie cykl: żaden
   z zablokowanych kanałów nie zatrzymał cyklu ani nie podstawił danych.
