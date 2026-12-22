# AUDIT V6 — pkt 1: CASH / DEFENSIVE jako prawdziwa strategia defensywna (DEF)

Paper trading only. Zakres: `strategies.py`, `portfolios.py`,
`tests/test_auditv6_defensive.py`. Bez zmian w `broker.py`,
`execution_engine.py`, `report.py`, `db.py`, `config.py`.

## Przyczyna (stan przed)

`main_defensive` „Cash / Defensive" był klonem `main_meanrev`: ta sama
rodzina MRV i te same parametry `_variant_params("MRV", 4)`, te same
reguły ryzyka `MAIN_RISK`. Jedyna różnica — opis tekstowy. Deklarowane
„większość w gotówce" nie miało żadnego pokrycia w kodzie: portfel mógł
zainwestować do 4 × 25% = ~100% kapitału.

Testy przed poprawką: `tests/test_auditv6_defensive.py` — **10 failed**
(rodzina MRV zamiast DEF, brak `defensive_params`, brak migracji, brak
limitu ekspozycji, brak wyjścia po czasie).

## Projekt strategii DEF (`strategies.defensive_params`, `strategies._def_signal`)

Osobna rodzina sygnałowa `DEF` w `strategies.signal_for` (nie jest
wariantem labu — 100 wariantów i rodziny labu bez zmian). Logika,
kolejność w `_def_signal`:

1. **Bramka zmienności (najpierw):** `ATR/cena > atr_pct_max = 3,5%`
   → `HOLD` z `reason="volatility_gate"`, bez względu na inne warunki.
   Uzasadnienie: defensywa nie handluje w panice; wysoki ATR to reżim,
   w którym dołki nie są „okazją", tylko niestabilnością. MRV w tych
   samych warunkach kupuje — to główna obserwowalna różnica rodzin.
2. **Wyjście przy umiarkowanym odbiciu:** RSI ≥ `rsi_exit = 55` albo
   cena ≥ średnia Bollingera (`bb_mid`) → `SELL`. DEF nie goni zysku:
   realizuje odbicie dołka i wraca do gotówki.
3. **Wyjście po czasie:** `max_hold_hours = 72` — egzekwowane w
   `portfolios.run_portfolio_decisions` (zna `opened_at` pozycji;
   `signal_for` nie zna), op `def_time_exit`.
4. **Wejście — tylko sygnał jakości, wszystkie warunki jednocześnie:**
   RSI ≤ `rsi_buy = 28` (głębokie wyprzedanie; MRV kupuje już przy
   RSI < 41 i dotknięciu dolnej wstęgi) **oraz** cena > EMA200 **oraz**
   EMA200 niemalejąca względem 10 barów wstecz. Czyli kupowanie dołków
   wewnątrz długoterminowego trendu wzrostowego — nie łapanie
   spadających noży pod trendem (test: trend spadkowy + krach −15%:
   MRV kupuje, DEF = HOLD).
5. **Universe:** tylko `BTCUSDT`, `ETHUSDT` (najpłynniejsze instrumenty;
   defensywa nie potrzebuje szerokiego koszyka).
6. **Stop-loss szeroki:** `stop_loss_pct = 0.15` (pozostałe portfele
   0.10) w `DEFENSIVE_RISK` — pozycja kupiona w dołku dostaje miejsce
   na szum; ryzyko całości ogranicza limit ekspozycji, nie ciasny stop.

## Twardy limit 30/70 (egzekwowanie, nie deklaracja)

Źródło reguł: `portfolios.DEFENSIVE_RISK` zapisywane w `risk_rules`
portfela: `max_exposure_pct = 0.30`, `min_cash_pct = 0.70`,
`max_position_pct = 0.10`, `max_positions = 3`. Egzekwowanie w warstwie
`portfolios.run_portfolio_decisions` (broker.py nietknięty), dla każdego
portfela, którego `risk_rules` zawierają te klucze:

- **Sizing przed każdym BUY:** budżet = min(limit pozycji, gotówka,
  `0.30 × equity_bieżące − wartość_otwartych_pozycji`,
  `gotówka − 0.70 × equity_bieżące`) − bufor 0,1% equity na prowizje
  i poślizg. Wycena i pozycje są odświeżane przed każdym zakupem, więc
  kilka pozycji naraz też nie przekroczy limitu. Budżet < `MIN_ORDER_USD`
  → brak zakupu, op `exposure_cap_block`.
- **Przycinanie (`_enforce_exposure_cap`):** na początku przebiegu, gdy
  sam wzrost cen wypchnął ekspozycję ponad limit, największe pozycje są
  częściowo sprzedawane do limitu (z buforem 0,2%), op
  `exposure_cap_trim`. Limit obowiązuje więc nie tylko w chwili zakupu.
- Wycena niekompletna (`complete=False`) blokuje zakupy jak dotychczas.

## Migracja istniejącej bazy

`ensure_main_portfolios` nadal tworzy tylko brakujące portfele, ale po
pętli wywołuje `_migrate_defensive`: istniejący `main_defensive` w
starym kształcie (MRV) dostaje `family=DEF`, `version=DEF-MAIN v1`,
parametry DEF i `DEFENSIVE_RISK`. Gotówka, kapitał początkowy, status
i historia — nietknięte. Funkcja jest idempotentna (drugi przebieg bez
zmian, co pokrywa test migracji).

## Wyniki

Nowe testy po poprawce: **10 passed** (`tests/test_auditv6_defensive.py`),
w tym:

- różnica DEF ≠ MRV (rodzina, parametry, reguły) i migracja starego
  portfela (gotówka 27 123,00 zł próbna zachowana co do grosza),
- scenariusz wysokiej zmienności: MRV = BUY, DEF = HOLD
  (`volatility_gate`, ATR% > 3,5%),
- scenariusz spadającego noża: MRV = BUY, DEF = HOLD,
- symulacja krokowa (640 barów syntetycznych BTC/ETH, przebiegi co 4
  bary od kroku 300): ekspozycja sprawdzana po każdym przebiegu —
  **maks. zaobserwowana 18,82%**, min. gotówka **81,18%**, 18
  zrealizowanych zleceń BUY (symulacja faktycznie handluje),
- wymuszone BUY na 5 symbolach naraz (sizing limitu): ekspozycja
  **26,99%**, gotówka **73,01%**, 3 pozycje — limit trzyma przy kilku
  pozycjach jednocześnie,
- wyjście po czasie: pozycja starsza niż 72 h zamykana
  (`def_time_exit`).

Regresja: pełna suita domyślna (orderbook) — **476 passed** (w tym 10
nowych testów DEF; 0 failed). Podzbiór legacy (pliki korzystające
z fixture `conn_legacy` / trybu legacy: stage1, stage2,
test_auditv2_p0_broker, test_auditv2_p1_execution_mode) — **39 passed**.
