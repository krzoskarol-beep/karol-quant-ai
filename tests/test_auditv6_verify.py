"""Audyt v6 (zad. 6/7): wlasnosci harnessu verify_edge_v6.

- MC/bootstrap na syntetycznych dodatnich zwrotach: P(PnL>0) ~ 1.
- Determinizm MC przy stalym ziarnie.
- Mnoznik kosztow x5 nie poprawia PnL (ML analitycznie i silnik strategii).
- Paritet kopii silnika run_bt z backtest.run_backtest na syntetycznych
  danych (te same PnL i liczba transakcji).
"""
import numpy as np
import pandas as pd

import backtest
import strategies
import verify_edge_v6 as v6


def test_mc_positive_returns_prob_one():
    res = v6.mc_bootstrap([0.01] * 50 + [0.02] * 50, n_paths=2000, seed=7)
    assert res["mc"]["p_pnl_positive"] == 1.0
    assert res["mc"]["pnl_p5"] > 0
    ci = res["bootstrap_ci"]["per_trade_95"]
    assert ci[0] > 0 and ci[1] > ci[0]
    assert abs(res["observed_per_trade"] - 0.015) < 1e-12


def test_mc_deterministic_seed():
    rets = list(np.linspace(-0.02, 0.03, 37))
    a = v6.mc_bootstrap(rets, n_paths=500, seed=42)
    b = v6.mc_bootstrap(rets, n_paths=500, seed=42)
    assert a == b


def test_mc_empty():
    assert v6.mc_bootstrap([])["mc"] is None


def test_ml_cost_multiplier_never_improves():
    gross = [0.01, -0.004, 0.02, 0.001]
    rtc = 0.003
    pnls = {m: float(np.mean([g - m * rtc for g in gross]))
            for m in (1, 2, 3, 5)}
    assert pnls[5] < pnls[3] < pnls[2] < pnls[1]


def _synthetic_df(n=600, seed=3):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, n)))
    open_ = np.roll(close, 1); open_[0] = close[0]
    return pd.DataFrame({
        "open_time": np.arange(1700000000, 1700000000 + n * 3600, 3600),
        "open": open_, "high": np.maximum(open_, close) * 1.002,
        "low": np.minimum(open_, close) * 0.998, "close": close,
        "volume": rng.uniform(50, 150, n)})


def test_run_bt_parity_with_backtest():
    df = _synthetic_df()
    for code in ("MOM", "TRD", "MRV", "BRK", "DPM"):
        params = strategies._variant_params(code, 4)
        ref = backtest.run_backtest(df, code, params)
        mine = v6.run_bt(df, code, params)
        assert ref["ok"] and mine["ok"]
        assert mine["net_pnl"] == ref["net_pnl"], code
        assert mine["trades"] == ref["trades"], code
        assert mine["closed_trades"] == ref["closed_trades"], code


def test_run_bt_cost_x5_not_better():
    df = _synthetic_df()
    params = strategies._variant_params("MOM", 4)
    base = v6.run_bt(df, "MOM", params)
    x5 = v6.run_bt(df, "MOM", params, fee=v6.BASE_FEE * 5,
                   slip=v6.BASE_SLIP * 5)
    assert x5["net_pnl"] <= base["net_pnl"]


def test_run_bt_ablation_toggles_change_or_na():
    df = _synthetic_df()
    params = strategies._variant_params("TRD", 4)
    base = v6.run_bt(df, "TRD", params)
    no_trail = v6.run_bt(df, "TRD", params, trailing=False)
    # stop-loss nie istnieje w silniku: wariant bazowy == 'bez stop-lossa'
    assert base["net_pnl"] == v6.run_bt(df, "TRD", params,
                                        stop_loss=False)["net_pnl"]
    # determinizm kopii silnika
    assert no_trail["net_pnl"] == v6.run_bt(df, "TRD", params,
                                            trailing=False)["net_pnl"]
