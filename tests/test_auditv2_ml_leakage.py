"""Audyt v2, P0-8: data leakage w ml_engine (dane syntetyczne, jak stage7).

Dowody wycieku na starym kodzie:
- walk_forward()/walk_forward_pnl() dzieliły WIERSZE co `fold` wierszy
  z embargo = horizon WIERSZY. Przy 2+ symbolach o wspólnych timestampach
  granica foldu przecinała jeden timestamp: ten sam moment był jednocześnie
  w train i test, a etykiety treningowe (horyzont H świec) nachodziły na
  okres testowy (brak purge w czasie). Embargo w wierszach to ~H/liczba
  symboli świec — za małe.
- _calibrate() używał CalibratedClassifierCV(cv=3): losowe foldy CV
  mieszają przyszłość z przeszłością.

Poprawka: granice foldów na UNIKALNYCH timestampach, purge próbek, których
okno etykiety [ts, ts+H*świeca] nachodzi na test, dodatkowe embargo >= H
świec, kalibracja chronologiczna (fit 80% czasu / kalibracja ostatnie 20%).
"""
import numpy as np
import pandas as pd
import pytest

import ml_engine

H = ml_engine.HORIZON
CANDLE = 3600  # config.CANDLE_INTERVAL == '1h'


def synth_df(n=420, seed=7, drift=0.0004):
    """Losowy spacer — dane TESTOWE generowane lokalnie (jak w stage7)."""
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, 0.01, n)
    close = 100 * np.exp(np.cumsum(rets))
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    return pd.DataFrame({
        "open_time": np.arange(1_700_000_000, 1_700_000_000 + n * 3600, 3600),
        "open": open_, "high": close * 1.003, "low": close * 0.997,
        "close": close, "volume": rng.uniform(50, 150, n)})


def frames():
    # DWA symbole o IDENTYCZNYCH timestampach — warunek wycieku P0-8.
    return {"BTCUSDT": synth_df(seed=7), "ETHUSDT": synth_df(seed=11)}


def _logreg():
    return ml_engine.candidate_models()["logreg"]


# --------------------------------------------------------------- foldy czasowe
@pytest.mark.parametrize("wf_call", [
    lambda fr: ml_engine.walk_forward(*ml_engine.build_dataset(fr),
                                      _logreg()),
    lambda fr: ml_engine.walk_forward_pnl(fr, _logreg()),
])
def test_no_timestamp_in_train_and_test_same_fold(wf_call):
    res = wf_call(frames())
    assert res is not None
    assert "fold_test_ts" in res and "fold_train_ts" in res, \
        "walk_forward ma zwracać timestampy foldów (dowód braku leakage)"
    assert len(res["fold_test_ts"]) >= 2
    for train_ts, test_ts in zip(res["fold_train_ts"], res["fold_test_ts"]):
        assert train_ts and test_ts
        assert not (set(train_ts) & set(test_ts)), \
            "ten sam timestamp w train i test tego samego foldu = leakage"


@pytest.mark.parametrize("wf_call", [
    lambda fr: ml_engine.walk_forward(*ml_engine.build_dataset(fr),
                                      _logreg()),
    lambda fr: ml_engine.walk_forward_pnl(fr, _logreg()),
])
def test_purge_and_embargo_gap_at_least_horizon(wf_call):
    res = wf_call(frames())
    assert res is not None and res["fold_train_ts"]
    for train_ts, test_ts in zip(res["fold_train_ts"], res["fold_test_ts"]):
        gap = min(test_ts) - max(train_ts)
        # purge: okno etykiety ostatniej próbki treningowej [ts, ts+H*świeca]
        # NIE nachodzi na test ORAZ embargo >= H świec
        assert max(train_ts) + H * CANDLE < min(test_ts)
        assert gap >= H * CANDLE, f"przerwa train->test {gap}s < {H * CANDLE}s"


# ------------------------------------------------- przyszłość nie zmienia przeszłości
def test_future_change_does_not_change_past_samples_or_folds():
    fr = frames()
    X1, y1, metas1 = ml_engine.build_dataset(fr)
    uniq = sorted({m[0] for m in metas1})
    T = uniq[len(uniq) // 2]

    fr2 = {}
    for sym, df in fr.items():
        d = df.copy()
        future = d["open_time"] > T + H * CANDLE  # zmiana TYLKO przyszłości
        for col in ("open", "high", "low", "close"):
            d.loc[future, col] = d.loc[future, col] * 5.0
        fr2[sym] = d
    X2, y2, metas2 = ml_engine.build_dataset(fr2)

    assert metas1 == metas2  # te same próbki, te same timestampy
    past = np.array([m[0] <= T for m in metas1])
    # cechy próbek o ts <= T: wyłącznie dane <= ts, więc bez zmian
    np.testing.assert_allclose(X1[past], X2[past])
    # etykiety próbek o ts <= T liczone na [ts, ts+H] <= T+H: bez zmian
    np.testing.assert_array_equal(y1[past], y2[past])

    # podział foldów (timestampy testowe) nie zależy od przyszłych cen
    wf1 = ml_engine.walk_forward(X1, y1, metas1, _logreg())
    wf2 = ml_engine.walk_forward(X2, y2, metas2, _logreg())
    assert wf1["fold_test_ts"] == wf2["fold_test_ts"]
    assert wf1["fold_train_ts"] == wf2["fold_train_ts"]


def test_features_and_labels_causal_under_strict_future_change():
    # Zmiana cen zaraz PO czasie T: cechy o ts <= T bez zmian; etykiety
    # tylko dla próbek, których okno [ts, ts+H] w całości <= T.
    fr = frames()
    X1, y1, metas1 = ml_engine.build_dataset(fr)
    uniq = sorted({m[0] for m in metas1})
    T = uniq[len(uniq) // 2]
    fr2 = {}
    for sym, df in fr.items():
        d = df.copy()
        future = d["open_time"] > T
        for col in ("open", "high", "low", "close"):
            d.loc[future, col] = d.loc[future, col] * 5.0
        fr2[sym] = d
    X2, y2, metas2 = ml_engine.build_dataset(fr2)
    ts = np.array([m[0] for m in metas1])
    np.testing.assert_allclose(X1[ts <= T], X2[ts <= T])
    np.testing.assert_array_equal(y1[ts + H * CANDLE <= T],
                                  y2[ts + H * CANDLE <= T])


# --------------------------------------------------------------- kalibracja
def test_calibration_is_chronological_not_random_cv(monkeypatch):
    import sklearn.calibration as skcal

    calls = []
    real = skcal.CalibratedClassifierCV

    class Spy(real):
        def __init__(self, *a, **kw):
            calls.append(kw.get("cv", a[2] if len(a) > 2 else None))
            super().__init__(*a, **kw)

    monkeypatch.setattr(skcal, "CalibratedClassifierCV", Spy)
    rng = np.random.default_rng(3)
    X = rng.normal(0, 1, (400, len(ml_engine.FEATURE_NAMES)))
    y = (X[:, 0] + rng.normal(0, 0.5, 400) > 0).astype(float)
    model = ml_engine._calibrate(_logreg()(), X, y)  # _logreg() = konstruktor
    assert model is not None and hasattr(model, "predict_proba")
    # kalibracja chronologiczna: prefit na pierwszych 80% + kalibracja na
    # ostatnich 20% czasu, NIE losowe cv=3
    assert calls, "oczekiwano kalibracji przy próbce >= 300"
    assert all(c == "prefit" for c in calls), f"cv={calls} — losowe foldy CV"


# --------------------------------------------------------------- holdout
def test_evaluate_holdout_is_time_separated():
    out = ml_engine.evaluate_holdout(frames(), _logreg())
    assert out is not None
    assert out["n_holdout"] > 0
    assert 0.0 <= out["auc_oos"] <= 1.0
    # trening do holdoutu: purge — okno etykiety nie nachodzi na holdout
    assert out["train_max_ts"] + H * CANDLE < out["holdout_start_ts"]


def test_train_candidates_reports_holdout(conn):
    rep = ml_engine.train_candidates(conn, frames(), force=True)
    assert rep["trained"] is True
    champ = ml_engine.current_champion(conn)
    metrics = __import__("json").loads(champ["metrics"])
    assert "holdout" in metrics and metrics["holdout"] is not None
    assert metrics["holdout"]["n_holdout"] > 0


# --------------------------------------------------------------- P2-20: awans
def test_promotion_gate_requires_auc_parity():
    champ = {"pnl_per_trade": 0.001, "auc_oos": 0.70, "trades": 50}
    # lepszy PnL, ale AUC dużo gorsze (> 0.02 poniżej championa) -> odrzuć
    ok, reason = ml_engine._promotion_decision(
        champ, {"pnl_per_trade": 0.002, "auc_oos": 0.60, "trades": 50})
    assert ok is False and "auc" in reason.lower()
    # lepszy PnL i AUC w tolerancji 0.02 -> awans
    ok, reason = ml_engine._promotion_decision(
        champ, {"pnl_per_trade": 0.002, "auc_oos": 0.69, "trades": 50})
    assert ok is True
    # za mało transakcji -> odrzuć (warunek istniejący wcześniej)
    ok, reason = ml_engine._promotion_decision(
        champ, {"pnl_per_trade": 0.002, "auc_oos": 0.75, "trades": 5})
    assert ok is False
    # gorszy PnL -> odrzuć
    ok, reason = ml_engine._promotion_decision(
        champ, {"pnl_per_trade": 0.0005, "auc_oos": 0.75, "trades": 50})
    assert ok is False
