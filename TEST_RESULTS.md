# KAROL QUANT AI — WYNIKI TESTU KOŃCOWEGO (rozdz. 39)

Data testu: 2026-12-20/21 (czas serwera UTC; lokalnie Chicago wieczór 20.12).
Środowisko: czysta baza SQLite (start od zera), rzeczywiste dane live.
Skrypt: `tests/run_final_test.py`, pełny log: `logs/final_test_output.txt`.
Wynik: **26/26 sprawdzeń zaliczonych.**

| # | Sprawdzenie | Wynik (rzeczywisty) |
|---|---|---|
| 1 | Pobiera rzeczywiste ceny (Binance) | OK — BTC: 500 świec 1h, cena ~45 606 USD (live) |
| 2 | Zapisuje dane w bazie | OK — 4 000 wierszy świec po pierwszym pobraniu (8 symboli × 500) |
| 3 | Dane makro Yahoo | OK — ^GSPC, ^IXIC, ^VIX, GC=F, CL=F, DX-Y.NYB, każdy > 50 świec dziennych |
| 4 | 12 portfeli głównych | OK — n=12 |
| 5 | 100 wariantów labu | OK — n=100 |
| 6 | Kapitał labu 600 000 USD | OK — suma = 600 000 (100 × 6 000) |
| 7 | Symulowane zakupy | OK — zlecenie 12 000 USD wykonane w 3 chunkach |
| 8 | Prowizje 0,1% | OK — np. fee 4,00 USD od gross 4 000 USD |
| 9 | Partial fills | OK — flagi partial=1 na chunkach dużego zlecenia |
| 10 | Reakcja na spadki | OK — sprzedaż po −3% wykonana, poślizg podwyższony |
| 11 | Trailing stop | OK — po +20% stop ustawiony powyżej ceny wejścia; po spadku wykonany (1 stop) |
| 12 | Transakcje z decyzji portfeli + labu | OK — 116 transakcji łącznie (main: 17 operacji, lab: 73 operacje w przebiegu testowym) |
| 13 | Trening modelu ML | OK — regresja logistyczna (numpy) trenowana na świecach BTC |
| 14 | Crash Risk Engine | OK — score 30,6/100, pasmo „umiarkowane" |
| 15 | Early Opportunity Detector | OK — BTC score 24,8 ze składnikami |
| 16 | Detektor manipulacji | OK — BTC Risk Score 3,0/100 |
| 17 | Backtest | OK — TRD na BTC: 5 transakcji, PnL −461 USD (wynik ujemny — raportowany uczciwie) |
| 18 | Walk-forward OOS | OK — 3 foldy, średni PnL −56,02 USD |
| 19 | Ranking ewolucji 20/30/30/20 | OK — keep=20, optimize=30, combine=30, explore=20 |
| 20 | Readiness | OK — main_core = LEVEL 1 (uczciwie; L5 wymaga 90 dni forward) |
| 21 | Pamięć historyczna | OK — 30 podobnych sytuacji, mediana wyniku po kosztach −0,24% |
| 22 | Audytor | OK — 112/112 portfeli spójnych, 0 incydentów po poprawce heurystyki duplikatów |
| 23 | Diagnostyka + backup | OK — backup SQLite utworzony i zweryfikowany |
| 24 | Raport dzienny | OK — reports/raport_2026-12-21_0301.txt (20 punktów) |
| 25 | Dashboard HTML | OK — dashboard.html, 3 712 B, mobile-friendly |
| 26 | Restart odtwarza stan | OK — nowe połączenie: 112 portfeli, 116 transakcji |

## Dodatkowa weryfikacja: alokacja kapitału (rozdz. 32)
`logs/allocation_check.txt` — wszystkie 7 metod (Equal Weight, Risk Parity, Inverse Volatility, Minimum Variance, HRP, Fractional Kelly, Signal Quality) zwraca wagi sumujące się z gotówką do 1,0; Risk Parity po optymalizacji scipy daje wkłady ryzyka 0,25 na każde z 4 aktywów (cel spełniony). Fractional Kelly na danych o słabych zwrotach daje 100% gotówki — zachowanie zgodne ze specyfikacją.

## Dodatkowy przebieg produkcyjny (run_cycle.py, po teście)
- Czas cyklu: 14,7 s; audyt OK; diagnostyka OK.
- News RSS: 90 wiadomości (CoinDesk/Cointelegraph/Fed/SEC), sentyment średni −0,081.
- Decyzje w bazie po cyklu: 1 179; eksperymenty counterfactual oczekujące na dojrzenie: 380; otwarte pozycje: 90; głosy agentów: 12 (konsensus BTC: HOLD 0,082).
- Crash Risk w cyklu: 26,7 (umiarkowane); reżim globalny: risk-on.
- Raport dzienny z run_daily_report.py: reports/raport_2026-12-21_0303.txt.

## NIE zaliczone / ograniczenia (uczciwie)
- **WebSocket Binance**: klient `websocket-client 1.9.2` zainstalowany, moduł `ws_stream.py` gotowy, ale połączenie wss:// jest blokowane przez proxy środowiska (timeout tunelu SSL na stream.binance.com i data-stream.binance.vision). System działa na REST pollingu — zadanie dopuszczało ten wariant.
- **Funding rate / Open Interest (fapi.binance.com)**: HTTP 451 (ograniczenie geograficzne) z tego środowiska — wartości niedostępne; strategie Whale działają na wolumenie/cenie, funding traktowany jako brak danych.
- **sklearn**: niedostępny (PEP 668; venv powodował konflikt binarny numpy z systemowym pandas). ML = własna regresja logistyczna na numpy (zgodnie z wariantem zapasowym ze specyfikacji zadania).
- **Backtest/walk-forward na bieżących danych**: wyniki ujemne dla testowanych parametrów TRD/MOM — to rzeczywisty wynik, nie błąd; żadna strategia nie jest promowana.
- **Dashboard na urządzeniach mobilnych**: HTML responsywny (viewport + proste style), niezweryfikowany na fizycznym urządzeniu.
- **Ewolucja tygodniowa i LEVEL 5**: wymagają czasu (cykle tygodniowe / 90 dni forward) — mechanizmy zaimplementowane i przetestowane jednostkowo, długoterminowa weryfikacja w toku.
