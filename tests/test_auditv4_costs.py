"""Audyt v4 (zad. 9): SPÓJNE KOSZTY między backtest.py, benchmarks.py,
brokerem (legacy + orderbook) i ml_engine.

Jedno źródło prawdy: config.FEE_RATE (prowizja) i config.SLIPPAGE_RATE
(poślizg bazowy). Koszt jednej strony = FEE + SLIPPAGE; round-trip = 2x.
Przed poprawką benchmarks.py liczył WSZYSTKIE benchmarki bez kosztów
(B&H, BTC, equal-weight, SMA), podczas gdy wynik strategii był netto —
porównanie było niespójne.
"""
import inspect

import pandas as pd
import pytest

import backtest
import benchmarks
import broker as broker_mod
import config
import execution_engine
import ml_engine

C = config.FEE_RATE + config.SLIPPAGE_RATE


def test_single_source_of_truth_values():
    assert benchmarks.per_side_cost_rate() == pytest.approx(C)
    assert ml_engine.ROUND_TRIP_COST == pytest.approx(2 * C)
    # broker legacy: poślizg bazowy (bez premii za ruch/zmienność) = config
    assert broker_mod.slippage_rate(0.0, 0.0) == pytest.approx(
        config.SLIPPAGE_RATE)
    # silnik orderbook dla domyślnej giełdy: prowizja = config.FEE_RATE
    assert config.EXCHANGE_FEES[config.DEFAULT_EXECUTION_EXCHANGE] == \
        pytest.approx(config.FEE_RATE)
    # backtest bierze koszty z config, nie z własnych stałych
    src = inspect.getsource(backtest)
    assert "config.FEE_RATE" in src and "config.SLIPPAGE_RATE" in src


def test_buy_and_hold_benchmark_is_net_of_round_trip_costs():
    s = pd.Series([100.0, 110.0])
    gross = 0.10
    net = benchmarks._net_ret(s)
    assert net == pytest.approx((1 - C) ** 2 * (1 + gross) - 1)
    assert net < gross


def test_benchmark_costs_follow_config(monkeypatch):
    s = pd.Series([100.0, 110.0])
    monkeypatch.setattr(config, "FEE_RATE", 0.0)
    monkeypatch.setattr(config, "SLIPPAGE_RATE", 0.0)
    assert benchmarks._net_ret(s) == pytest.approx(0.10)
    assert benchmarks.per_side_cost_rate() == 0.0


def test_sma_baseline_net_below_gross_and_zero_cost_limit(monkeypatch):
    # trend rosnący z korektami: SMA(10/30) ma pozycje i przełączenia
    vals = [100 + i * 0.5 + (3 if i % 17 == 0 else 0) for i in range(120)]
    s = pd.Series([float(v) for v in vals])
    net = benchmarks._sma_baseline_return(s)
    assert net is not None
    monkeypatch.setattr(config, "FEE_RATE", 0.0)
    monkeypatch.setattr(config, "SLIPPAGE_RATE", 0.0)
    gross = benchmarks._sma_baseline_return(s)
    assert gross is not None and net < gross


def test_equal_weight_net_applies_costs(monkeypatch):
    a = pd.Series([100.0, 101.0, 102.0, 103.0],
                  index=[0, 3600, 7200, 10800])
    b = pd.Series([100.0, 99.0, 98.0, 97.0],
                  index=[0, 3600, 7200, 10800])
    net = benchmarks._equal_weight_net({"A": a, "B": b})
    assert net is not None
    monkeypatch.setattr(config, "FEE_RATE", 0.0)
    monkeypatch.setattr(config, "SLIPPAGE_RATE", 0.0)
    gross = benchmarks._equal_weight_net({"A": a, "B": b})
    assert gross is not None and net < gross
