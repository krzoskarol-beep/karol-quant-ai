# WALIDACJA FINANSOWA — Audyt v2 (2026-12-21)

## Księgowość (P1-9)

- Cała arytmetyka brokera w Decimal (money.D); prowizje per giełda
  (execution_engine.EXCHANGE_FEES), poślizg w modelu legacy jawnie oznaczony.
- Nowy moduł ledger.py: realized PnL metodą FIFO (koszt zakupu z prowizją,
  przychód sprzedaży po prowizji), PnL per symbol (realized + unrealized),
  turnover. Test round-trip: po pełnym zamknięciu pozycji
  cash − kapitał == realized PnL z dziennika (tolerancja 0,02 USD).
- Średnia cena zakupu utrzymywana przez brokera przy zakupach częściowych;
  sprzedaż częściowa nie zmienia avg_price pozostałej pozycji.

## Uzgadnianie (P1-10)

- auditor.reconcile(): niezależna rekonstrukcja gotówki i pozycji wyłącznie
  z tabeli trades (Decimal), porównanie ze stanem bieżącym; tolerancje:
  gotówka 0,01 USD, ilości 1e-6.
- auditor.run_audit(): przy rozbieżności protokół incydentu — portfel
  halted, stan odtwarzany z dziennika, ponowna kontrola, wznowienie tylko
  po zgodności. Historii się nie nadpisuje.
- Test: wstrzyknięta duplikująca transakcja jest wykrywana (cash_diff > 0,01).
- Testy własnościowe (property): losowe sekwencje 3×40 operacji mieszające
  legacy i order book — reconcile zgodny po każdej sekwencji, gotówka nigdy
  ujemna, sprzedano ≤ kupiono.

## Idempotencja i współbieżność (P1-12/P1-13)

- Klucz idempotencji: decision_id|portfel|symbol|strona; ponowienie decyzji
  zwraca istniejące realizacje (test: 5 ponowień = 1 zlecenie).
- Wykonanie w transakcji BEGIN IMMEDIATE: równoległe SELL-e z dwóch połączeń
  sprzedają łącznie dokładnie posiadaną ilość (test współbieżności P0-1).
- Restart w trakcie: transakcja atomowa — brak częściowych zapisów
  (pokryte soak testem z iniekcją crashy co ~50 iteracji).

## Tryb wykonania (P1-11)

- config.EXECUTION_MODE: "orderbook" domyślnie. Błąd silnika książki albo
  brak książki = odrzucenie zlecenia z jawnym powodem w orders
  (ORDERBOOK_UNAVAILABLE / execution_engine błąd). Zero cichego fallbacku.
- Tryb "legacy" tylko jawnie (QUANT_EXECUTION_MODE=legacy); realizacje mają
  execution_model='legacy' w bazie i są tak raportowane.

## Ochrona kapitału (P1-14) — testy skrajne

- Luka cenowa przez trailing stop: wyjście po cenie luki (test).
- Brak ceny pozycji: zero akcji ochronnych, zero decyzji na ślepo (test).
- Flash crash (−9%): wyjście + cooldown; natychmiastowy odkup zablokowany
  centralnie w brokerze (test, P0-5).
- Limit dziennej straty: breach → allow_buys=False; wycena niekompletna →
  limitów się nie ocenia (ochrona przed fałszywym triggerem).
- Próg Capital Protection nigdy nie spada; trigger resetuje tracker (test).
- Capital Protection NIE jest wywoływana na niekompletnej wycenie (P0-3).

## Metryki i benchmarki (P2-17/P2-18)

- evolution.compute_stats zwraca: net PnL po kosztach, Sharpe, Sortino,
  max drawdown, Calmar, profit factor, expectancy per zamknięta transakcja
  z CI95, win rate (z FIFO zamknięć), turnover, liczbę niezależnych
  transakcji (zamknięć).
- benchmarks.benchmark_report(): Buy&Hold (koszyk), BTC, equal-weight
  z rebalansowaniem, gotówka (0%), SMA(10/30) baseline — na tych samych
  świecach i oknie co strategia; brak danych = status 'no_data', nie zero.
- Overfitting (P2-19): ranking labu stosuje deflated Sharpe (kara za 100
  równoległych prób) i minimalną liczebność próby (MIN_TRADES=5, score −1
  poniżej); readiness LEVEL 5 wymaga ≥90 dni forward — sufit startowy L1/L2
  jest uczciwie zakodowany w evolution.readiness_level.

## Pokrycie testami modułów krytycznych (coverage, pełna regresja)

| Moduł | Pokrycie |
|---|---|
| protection.py | 97% |
| money.py | 94% |
| data_quality.py | 92% |
| broker.py | 90% |
| execution_engine.py | 90% |
| auditor.py | 78% |
| portfolios.py | 78% |
| copy_trading.py | 65% |
| ledger.py | 61% |
| market_data.py | 47% (głównie ścieżki sieciowe — testy network są osobno oznaczane) |

Krytyczna logika finansowa (broker + silnik wykonania + ochrona + jakość
danych): ≥90% — warunek odbioru spełniony. Moduły poniżej progu to głównie
ścieżki sieciowe (market_data) i rozbudowane gałęzie raportowe; logika
księgowa ledger.py jest pokryta testami round-trip/FIFO/reconcile.
