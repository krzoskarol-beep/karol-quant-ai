"""Audyt v3, strumień ML: P0-5 (luki w danych) + P8 (bramka promocji).

P0-5: build_dataset() liczył etykiety `shift(-horizon)` WIERSZOWO.
Po luce czasowej w danych jednego symbolu etykieta próbki sprzed luki
sięgała ceny PO luce (z przyszłości względem nominalnego końca etykiety),
a purge/embargo liczone od startu próbki tego nie widziały.

Scenariusz reprodukcyjny (obowiązkowy): frames() z audytu v2; T = początek
drugiego foldu testowego; usuwamy 12 h świec ETH bezpośrednio przed T;
BTC kompletne; close ETH od T do T+3h x5.
PRZED poprawką: zmieniały się dokładnie 4 etykiety treningowe foldu 2
(próbki ETH o ts = T-16h..T-13h, których wierszowy shift(-4) po usunięciu
12 wierszy lądował na cenach T..T+3h).
PO poprawce: żadna etykieta treningowa się nie zmienia, a próbki
przecinające lukę są odrzucane z datasetu (brak świecy docelowej
o ts == t + horizon*świeca).
"""
import numpy as np
import pytest

import ml_engine
from tests.test_auditv2_ml_leakage import frames

H = ml_engine.HORIZON
CANDLE = 3600


def _gap_scenario():
    """Zwraca (T, oryginalny dataset, zmodyfikowane frames)."""
    fr = frames()
    X1, y1, metas1 = ml_engine.build_dataset(fr)
    folds = ml_engine._time_folds(metas1)
    assert len(folds) >= 2
    T = folds[1]["test_ts"][0]
    eth = fr["ETHUSDT"]
    gap = (eth["open_time"] >= T - 12 * CANDLE) & (eth["open_time"] < T)
    eth2 = eth[~gap].copy()
    chg = (eth2["open_time"] >= T) & (eth2["open_time"] <= T + 3 * CANDLE)
    eth2.loc[chg, "close"] = eth2.loc[chg, "close"] * 5.0
    fr2 = {"BTCUSDT": fr["BTCUSDT"], "ETHUSDT": eth2}
    return T, (X1, y1, metas1), fr2


# ------------------------------------------------------------ P0-5: luki
def test_gap_future_prices_do_not_change_training_labels():
    T, (X1, y1, metas1), fr2 = _gap_scenario()
    orig = {(m[0], m[1]): y for m, y in zip(metas1, y1)}
    X2, y2, metas2 = ml_engine.build_dataset(fr2)
    folds2 = ml_engine._time_folds(metas2)
    fold2 = [f for f in folds2 if f["test_ts"][0] == T]
    assert fold2, "fold testowy zaczynający się w T musi istnieć (BTC kompletne)"
    diffs = []
    for idx in fold2[0]["train_idx"]:
        m = metas2[idx]
        key = (m[0], m[1])
        if key in orig and orig[key] != y2[idx]:
            diffs.append(key)
    assert diffs == [], (
        f"{len(diffs)} etykiet treningowych zmieniło się po zmianie cen "
        f"ETH po luce: {diffs}")


def test_gap_crossing_samples_are_rejected():
    T, (X1, y1, metas1), fr2 = _gap_scenario()
    X2, y2, metas2 = ml_engine.build_dataset(fr2)
    present = {(m[0], m[1]) for m in metas2}
    # próbki ETH sprzed T, których świeca ISTNIAŁA w zmodyfikowanych danych
    # (nie leżą w samej luce), a mimo to zniknęły z datasetu = odrzucone,
    # bo świeca docelowa etykiety wpada w lukę
    rejected = [(ts, sym) for (ts, sym) in
                {(m[0], m[1]) for m in metas1}
                if sym == "ETHUSDT" and ts < T
                and (ts, sym) not in present
                and not (T - 12 * CANDLE <= ts < T)]
    assert len(rejected) > 0, "próbki przecinające lukę muszą być odrzucone"
    # dokładnie te 4 próbki, których etykieta przecina lukę (T-16h..T-13h)
    assert sorted(ts for ts, _ in rejected) == \
        [T - k * CANDLE for k in (16, 15, 14, 13)]


def test_metas_carry_exact_label_end_ts():
    X, y, metas = ml_engine.build_dataset(frames())
    assert metas, "dataset nie może być pusty"
    for m in metas:
        assert len(m) >= 3, "meta musi nieść label_end_ts jako 3. element"
        ts, sym, label_end = m[0], m[1], m[2]
        assert label_end == ts + H * CANDLE, (
            f"label_end_ts {label_end} != ts+horizon {ts + H * CANDLE}")


def test_fold_purge_uses_label_end_not_sample_start():
    # Dla każdego foldu: label_end OSTATNIEJ próbki treningowej musi być
    # <= test_start - embargo, embargo >= horizon*świeca.
    X, y, metas = ml_engine.build_dataset(frames())
    for f in ml_engine._time_folds(metas):
        test_start = f["test_ts"][0]
        train_label_ends = [metas[i][2] for i in f["train_idx"]]
        assert train_label_ends
        assert max(train_label_ends) <= test_start - H * CANDLE


def test_calibration_split_respects_label_end_and_embargo():
    # Kalibracja z metas: próbki kalibracyjne zaczynają się dopiero po
    # label_end ostatniej próbki fit + embargo (>= horizon*świeca).
    rng = np.random.default_rng(5)
    n = 400
    X = rng.normal(0, 1, (n, len(ml_engine.FEATURE_NAMES)))
    y = (X[:, 0] + rng.normal(0, 0.5, n) > 0).astype(float)
    base = 1_700_000_000
    metas = [(base + i * CANDLE, "BTCUSDT", base + (i + H) * CANDLE)
             for i in range(n)]
    split_info = ml_engine._calibration_split(metas)
    assert split_info is not None
    fit_idx, cal_idx = split_info
    assert len(fit_idx) and len(cal_idx)
    last_fit_label_end = max(metas[i][2] for i in fit_idx)
    first_cal_ts = min(metas[i][0] for i in cal_idx)
    assert first_cal_ts >= last_fit_label_end + H * CANDLE


# ------------------------------------------------------------ P8: promocja
def test_first_model_with_auc_04525_and_negative_pnl_not_promoted():
    ok, reason = ml_engine._promotion_decision(
        None, {"pnl_per_trade": -0.0028, "auc_oos": 0.4525, "trades": 88})
    assert ok is False
    assert reason  # jawny powód odrzucenia


def test_first_model_with_good_oos_metrics_promoted():
    ok, reason = ml_engine._promotion_decision(
        None, {"pnl_per_trade": 0.001, "auc_oos": 0.56, "trades": 50})
    assert ok is True


def test_first_model_auc_below_margin_not_promoted_even_with_pnl():
    ok, reason = ml_engine._promotion_decision(
        None, {"pnl_per_trade": 0.001, "auc_oos": 0.51, "trades": 50})
    assert ok is False and "auc" in reason.lower()


def test_first_model_negative_pnl_not_promoted_even_with_auc():
    ok, reason = ml_engine._promotion_decision(
        None, {"pnl_per_trade": -0.0001, "auc_oos": 0.60, "trades": 50})
    assert ok is False


def test_challenger_worse_than_champion_not_promoted():
    champ = {"pnl_per_trade": 0.002, "auc_oos": 0.60, "trades": 50}
    # gorszy PnL
    ok, _ = ml_engine._promotion_decision(
        champ, {"pnl_per_trade": 0.001, "auc_oos": 0.65, "trades": 50})
    assert ok is False
    # lepszy PnL, ale regresja AUC > 0.01
    ok, reason = ml_engine._promotion_decision(
        champ, {"pnl_per_trade": 0.003, "auc_oos": 0.58, "trades": 50})
    assert ok is False and "auc" in reason.lower()
    # lepszy PnL i AUC w tolerancji 0.01 -> awans
    ok, _ = ml_engine._promotion_decision(
        champ, {"pnl_per_trade": 0.003, "auc_oos": 0.595, "trades": 50})
    assert ok is True


def test_unpromoted_challenger_gets_observation_status(conn, monkeypatch):
    # Wymuszamy słabe metryki OOS challengera: brak championa NIE może
    # oznaczać automatycznego awansu; model ląduje w 'observation'
    # z powodem w raporcie.
    weak = {"auc_oos": 0.4525, "auc_train": 0.55, "trades": 88,
            "pnl_total": -0.25, "pnl_per_trade": -0.0028,
            "n_oos": 200, "base_rate": 0.4,
            "fold_test_ts": [], "fold_train_ts": []}
    monkeypatch.setattr(ml_engine, "walk_forward_pnl",
                        lambda *a, **k: dict(weak))
    monkeypatch.setattr(ml_engine, "evaluate_holdout",
                        lambda *a, **k: dict(weak, n_holdout=50,
                                             n_train=300, trades=88))
    rep = ml_engine.train_candidates(conn, frames(), force=True)
    assert rep["trained"] is True
    assert rep["promoted"] is False
    assert rep.get("challenger_rejected_reason")
    assert ml_engine.current_champion(conn) is None
    row = conn.execute("SELECT status FROM ml_models WHERE version=?",
                       (rep["challenger_version"],)).fetchone()
    assert row is not None and row["status"] == "observation"
