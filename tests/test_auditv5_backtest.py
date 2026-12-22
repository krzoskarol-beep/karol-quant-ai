"""Audyt v5 — BACKTEST: pakiet błędów P1 w backtest.py (na bazie 63db718).

(a) win_rate: 1 wygrana na 1 ZAMKNIĘTĄ transakcję pokazywała 50% zamiast
    100% — mianownik był wins + trades//2, a `trades` liczy kupna i
    sprzedaże. Poprawny mianownik = liczba zamkniętych transakcji.
(b) klasyfikacja zysku: transakcja o PnL netto -2,01 USD była liczona
    jako wygrana, bo PnL nie zawierał prowizji wejściowej (patrz d).
(c) profit_factor = suma zysków brutto / |suma strat brutto| — weryfikacja
    na ręcznym przykładzie dwóch transakcji (po naprawie PnL z (d)).
(d) prowizja wejściowa musi wchodzić do kosztu transakcji (PnL netto po
    WSZYSTKICH kosztach: prowizja+poślizg wejścia i wyjścia, stawki z
    config — spójnie z brokerem/benchmarkami po v4).
(e) pozycja otwarta na końcu backtestu ma być wyceniona po kosztach
    likwidacji (poślizg + prowizja sprzedaży), nie po gołym close.
(f) sizing pozycji: backtest używał max_position_pct * 2 (40% przy
    ustawieniu bazowym 20%). Ma używać TEJ SAMEJ wartości co broker:
    risk_rules["max_position_pct"] z fallbackiem config.MAX_POSITION_PCT
    (broker._position_limit_pct) — bez mnożnika i bez hardkodu.

Scenariusze są deterministyczne: sygnały podstawiane skryptem
(monkeypatch strategies.signal_for), ceny wykonania = close następnej
świecy (jak w run_backtest). Oczekiwane wartości liczone ręcznie,
niezależnie od implementacji backtestu, wyłącznie ze stałych config.
"""
import pandas as pd
import pytest

import backtest
import config
import strategies

FEE = config.FEE_RATE
SLIP = config.SLIPPAGE_RATE
PCT = strategies.BASE_RISK["max_position_pct"]  # ustawienie bazowe: 0.20


def make_df(closes):
    closes = [float(c) for c in closes]
    n = len(closes)
    return pd.DataFrame({
        "open": closes,
        "high": [c * 1.001 for c in closes],
        "low": [c * 0.999 for c in closes],
        "close": closes,
        "volume": [1000.0] * n,
    })


def scripted(monkeypatch, actions):
    it = iter(actions)

    def fake(code, params, window, context=None):
        return next(it, "HOLD"), 0.5, {}

    monkeypatch.setattr(strategies, "signal_for", fake)


def round_trip(cash, pct, buy_price, sell_price):
    """Ręczna arytmetyka jednej zamkniętej transakcji NETTO po kosztach.

    Zwraca (kapitał po transakcji, PnL netto). Koszt wejścia: poślizg w
    cenie wykonania + prowizja od wartości nominalnej. Koszt wyjścia:
    poślizg w cenie + prowizja od brutto. Stawki wyłącznie z config.
    """
    notional = cash * pct
    qty = notional / (buy_price * (1 + SLIP))
    entry_fee = notional * FEE
    gross = qty * sell_price * (1 - SLIP)
    exit_fee = gross * FEE
    proceeds = gross - exit_fee
    pnl = proceeds - (notional + entry_fee)
    return cash - notional - entry_fee + proceeds, pnl


def liquidation_value(cash_after_buy, qty, last_price):
    """Wartość likwidacji otwartej pozycji: sprzedaż po poślizgu, minus
    prowizja — te same stawki co przy zwykłej sprzedaży w backteście."""
    gross = qty * last_price * (1 - SLIP)
    return cash_after_buy + gross - gross * FEE


# ---------------------------------------------------------------- (a)
def test_a_win_rate_one_win_of_one_closed_trade_is_100pct(monkeypatch):
    closes = [100.0] * 80
    closes[32] = 110.0  # wykonanie SELL (świeca po sygnale z i=31)
    scripted(monkeypatch, ["BUY", "SELL"])
    res = backtest.run_backtest(make_df(closes), "MOM", {}, initial=10000.0)
    exp_final, exp_pnl = round_trip(10000.0, PCT, 100.0, 110.0)
    assert exp_pnl > 0  # sanity scenariusza: to jest wygrana transakcja
    assert res["ok"] is True
    assert res["wins"] == 1
    assert res["win_rate"] == 1.0  # było: 0.5
    assert res["closed_trades"] == 1
    assert res["final_equity"] == pytest.approx(exp_final, abs=0.01)
    assert res["net_pnl"] == pytest.approx(exp_pnl, abs=0.01)


# ------------------------------------------------------------ (b)+(d)
def test_b_small_gain_eaten_by_entry_fee_is_a_loss(monkeypatch):
    # Sprzedaż po 100,25: PnL PRZED prowizją wejściową > 0, ale PnL netto
    # po wszystkich kosztach < 0 (audyt: strata 2,01 USD jako "wygrana").
    closes = [100.0] * 80
    closes[32] = 100.25
    scripted(monkeypatch, ["BUY", "SELL"])
    res = backtest.run_backtest(make_df(closes), "MOM", {}, initial=10000.0)
    exp_final, exp_pnl = round_trip(10000.0, PCT, 100.0, 100.25)
    assert exp_pnl < 0  # sanity: netto to strata
    assert res["wins"] == 0
    assert res["win_rate"] == 0.0
    assert res["profit_factor"] == 0.0  # brak zysków brutto: gp = 0
    assert res["net_pnl"] == pytest.approx(exp_pnl, abs=0.01)
    assert res["final_equity"] == pytest.approx(exp_final, abs=0.01)


# ---------------------------------------------------------------- (c)
def test_c_profit_factor_matches_hand_example(monkeypatch):
    # Dwie zamknięte transakcje: wygrana (100 -> 110) i strata
    # (110 -> 100), druga na kapitale po pierwszej. PF liczony ręcznie:
    # PF = zysk brutto transakcji wygrywającej / |strata brutto|.
    closes = [100.0] * 80
    closes[32] = 110.0  # SELL #1
    closes[33] = 110.0  # BUY #2 (wykonanie po tej samej cenie)
    closes[34] = 100.0  # SELL #2
    scripted(monkeypatch, ["BUY", "SELL", "BUY", "SELL"])
    res = backtest.run_backtest(make_df(closes), "MOM", {}, initial=10000.0)
    cash1, pnl1 = round_trip(10000.0, PCT, 100.0, 110.0)
    cash2, pnl2 = round_trip(cash1, PCT, 110.0, 100.0)
    assert pnl1 > 0 and pnl2 < 0  # sanity scenariusza
    exp_pf = pnl1 / abs(pnl2)
    assert res["wins"] == 1
    assert res["win_rate"] == 0.5
    assert res["profit_factor"] == pytest.approx(exp_pf, abs=0.002)
    assert res["closed_trades"] == 2
    assert res["net_pnl"] == pytest.approx(cash2 - 10000.0, abs=0.01)


# ---------------------------------------------------------------- (e)
def _open_position_final(pct, last_price=120.0):
    """Ręczny kapitał końcowy: BUY po 100 (wykonanie close[31]), potem
    cena rośnie do last_price i pozycja zostaje otwarta do końca."""
    notional = 10000.0 * pct
    qty = notional / (100.0 * (1 + SLIP))
    cash_after_buy = 10000.0 - notional - notional * FEE
    return liquidation_value(cash_after_buy, qty, last_price), \
        cash_after_buy + qty * last_price


def _rising_df():
    # BUY wykonywany po close[31]=100; od świecy 40 cena = 120 (wzrost
    # sprawia, że sizing pozycji jest rozróżnialny w kapitale końcowym —
    # przy cenie płaskiej koszty są proporcjonalne i wartości się zlewają)
    return make_df([100.0] * 40 + [120.0] * 40)


def test_e_open_position_final_valuation_includes_liquidation_costs(monkeypatch):
    scripted(monkeypatch, ["BUY"])  # pozycja otwarta do końca backtestu
    res = backtest.run_backtest(_rising_df(), "MOM", {}, initial=10000.0)
    exp_final, mtm_no_costs = _open_position_final(PCT)
    assert res["final_equity"] == pytest.approx(exp_final, abs=0.01)
    # wycena końcowa realnie niższa od gołego mark-to-market o koszty
    # likwidacji (poślizg + prowizja od całej pozycji)
    assert res["final_equity"] < mtm_no_costs - 1.0


# ---------------------------------------------------------------- (f)
def test_f_position_size_uses_configured_limit_not_double(monkeypatch):
    # Ustawienie bazowe BASE_RISK = 20%: pozycja ma kosztować 20%
    # kapitału, nie 40% (było: max_position_pct * 2).
    scripted(monkeypatch, ["BUY"])
    res = backtest.run_backtest(_rising_df(), "MOM", {}, initial=10000.0)
    exp_final, _ = _open_position_final(PCT)
    assert res["final_equity"] == pytest.approx(exp_final, abs=0.01)


def test_f_position_size_follows_risk_rules_like_broker(monkeypatch):
    # Ta sama reguła co broker._position_limit_pct: wartość z reguł
    # ryzyka portfela (tu BASE_RISK), nie stała wpisana w backtest.
    monkeypatch.setitem(strategies.BASE_RISK, "max_position_pct", 0.10)
    scripted(monkeypatch, ["BUY"])
    res = backtest.run_backtest(_rising_df(), "MOM", {}, initial=10000.0)
    exp_final, _ = _open_position_final(0.10)
    assert res["final_equity"] == pytest.approx(exp_final, abs=0.01)


def test_f_position_limit_falls_back_to_config_like_broker(monkeypatch):
    # Brak max_position_pct w regułach ryzyka -> broker bierze
    # config.MAX_POSITION_PCT. Backtest ma robić tak samo (jedno źródło
    # prawdy w config), a nie zgadywać własną stałą.
    monkeypatch.delitem(strategies.BASE_RISK, "max_position_pct")
    scripted(monkeypatch, ["BUY"])
    res = backtest.run_backtest(_rising_df(), "MOM", {}, initial=10000.0)
    exp_final, _ = _open_position_final(config.MAX_POSITION_PCT)
    assert res["final_equity"] == pytest.approx(exp_final, abs=0.01)
