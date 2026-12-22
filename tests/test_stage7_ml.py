"""Etap 7 audytu: silnik ML — porównanie modeli, walk-forward, leakage,
kalibracja, champion/challenger, rollback, ABSTAIN. Dane syntetyczne
(generowane w teście, oznaczone jako syntetyczne — nie udają rynku)."""
import numpy as np
import pandas as pd
import pytest

import ml_engine


def synth_df(n=420, seed=7, drift=0.0004):
    """Losowy spacer z dryfem — dane TESTOWE generowane lokalnie."""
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
    return {"BTCUSDT": synth_df(seed=7), "ETHUSDT": synth_df(seed=11)}


def test_dataset_labels_net_of_costs():
    X, y, metas = ml_engine.build_dataset(frames())
    assert X.shape[1] == len(ml_engine.FEATURE_NAMES)
    assert len(y) > ml_engine.MIN_ROWS
    assert set(np.unique(y)) <= {0.0, 1.0}
    # etykieta uwzględnia koszt: próbka z minimalnym wzrostem < kosztu ma y=0
    assert y.mean() < 0.6  # przy dryfie 0,04% i koszcie 0,3% większość to 0


def test_features_are_causal_no_leakage():
    df = synth_df()
    X1 = ml_engine.build_features(df)
    df2 = df.copy()
    df2.loc[df2.index[-30:], "close"] *= 5.0  # zmiana TYLKO przyszłości
    X2 = ml_engine.build_features(df2)
    common = X1.index[:-35]
    pd.testing.assert_frame_equal(X1.loc[common], X2.loc[common])


def test_walk_forward_metrics():
    wf = ml_engine.walk_forward_pnl(frames(), ml_engine.candidate_models()["logreg"])
    assert wf is not None
    assert 0.0 <= wf["auc_oos"] <= 1.0
    assert wf["n_oos"] > 50
    assert "pnl_per_trade" in wf and "trades" in wf


def test_candidate_models_include_sklearn():
    models = ml_engine.candidate_models()
    assert {"logreg", "random_forest", "grad_boost"} <= set(models)


def test_train_promotes_first_champion(conn):
    rep = ml_engine.train_candidates(conn, frames(), force=True)
    assert rep["trained"] is True
    assert rep["promoted"] is True
    champ = ml_engine.current_champion(conn)
    assert champ is not None and champ["status"] == "champion"
    metrics = __import__("json").loads(champ["metrics"])
    assert "auc_oos" in metrics and "overfit_gap" in metrics


def test_train_throttle_no_new_data(conn):
    ml_engine.train_candidates(conn, frames(), force=True)
    rep2 = ml_engine.train_candidates(conn, frames(), force=False)
    assert rep2["trained"] is False  # brak nowych danych = brak retreningu


def test_predict_abstain_without_champion(conn):
    pred = ml_engine.predict_for_symbol(conn, synth_df())
    assert pred["action"] == "ABSTAIN" and pred["p_up"] is None


def test_predict_with_champion(conn):
    ml_engine.train_candidates(conn, frames(), force=True)
    pred = ml_engine.predict_for_symbol(conn, synth_df(seed=99))
    assert pred["action"] in ("BUY", "SELL", "ABSTAIN")
    assert pred["model_version"] is not None
    if pred["p_up"] is not None:
        assert 0.0 <= pred["p_up"] <= 1.0


def _register_fake(conn, version, status, drift_alert):
    import json as _json
    # Audyt v5, P0-1: model przywracany rollbackiem musi być
    # UDOKUMENTOWANYM byłym championem (flaga was_champion) i przechodzić
    # bramkę promocji — fixture niesie więc komplet metryk OOS
    # (auc_oos >= 0,52, >= 10 transakcji, pnl_per_trade > 0).
    conn.execute(
        "INSERT INTO ml_models(version, model_type, status, metrics, trained_at)"
        " VALUES (?,?,?,?, strftime('%s','now'))",
        (version, "logreg", status,
         _json.dumps({"pnl_per_trade": 0.001, "auc_oos": 0.60, "trades": 50,
                      "was_champion": True,
                      "drift": {"drift_alert": drift_alert}})))
    conn.commit()


def test_rollback_requires_drift(conn):
    _register_fake(conn, "ML-TEST-champ", "champion", drift_alert=False)
    _register_fake(conn, "ML-TEST-prev", "retired", drift_alert=False)
    out = ml_engine.rollback(conn)
    assert out["rolled_back"] is False  # brak alertu dryfu = brak rollbacku
    assert ml_engine.current_champion(conn)["version"] == "ML-TEST-champ"


def test_rollback_on_drift_alert(conn):
    _register_fake(conn, "ML-TEST-champ2", "champion", drift_alert=True)
    _register_fake(conn, "ML-TEST-prev2", "retired", drift_alert=False)
    out = ml_engine.rollback(conn)
    assert out["rolled_back"] is True
    assert ml_engine.current_champion(conn)["version"] == "ML-TEST-prev2"


def test_psi_detects_shift():
    rng = np.random.default_rng(1)
    a = rng.normal(0, 1, 1000)
    b = rng.normal(0.05, 1, 1000)
    c = rng.normal(3, 1, 1000)
    assert ml_engine._psi(a, b) < ml_engine._psi(a, c)
    assert ml_engine._psi(a, c) > 0.25
