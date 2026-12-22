"""Audyt v5, strumień ML: dwa błędy P0 w ml_engine.py.

BŁĄD 1 [P0] ROLLBACK: rollback() przywracał na championa NAJNOWSZY model
o statusie 'retired' — bez sprawdzenia, czy model kiedykolwiek był
championem i czy spełnia bramkę promocji. Niezależny audyt odtworzył,
że model z AUC 0,40 i stratą 1% na transakcję (nigdy niebędący
championem — zwykły odrzucony kandydat ma w train_candidates status
'retired') został w ten sposób championem.
Wymagana poprawka: rollback może przywrócić WYŁĄCZNIE model, który
  (i) ma udokumentowaną wcześniejszą promocję (faktycznie był
      championem — ślad w historii promocji / audit_log / metrykach)
  ORAZ
  (ii) przechodzi ponowną walidację tą samą bramką promocji
      (_promotion_decision: >=10 transakcji OOS, auc_oos >= 0,52,
      pnl_per_trade > 0 po kosztach) na bieżących danych — metrykach
      zapisanych w rejestrze albo, gdy podano frames, na świeżym
      evaluate_holdout (awaria holdoutu = odrzucenie, fail-closed).
Inaczej rollback jest odrzucony: kandydat NIE zostaje championem.

BŁĄD 2 [P0] AWARIA HOLDOUTU: w train_candidates wyjątek z
evaluate_holdout był połykany (holdouts[name] = None), a ścieżka
promocji spadała wtedy na metryki walk-forward — model mógł awansować
bez niezależnego holdoutu. Wymagana poprawka fail-closed: błąd/brak
holdoutu BLOKUJE promocję; nie ma awansu z samego walk-forward.
"""
import json

import pytest

import ml_engine
from tests.test_auditv2_ml_leakage import frames

GOOD = {"auc_oos": 0.60, "pnl_per_trade": 0.002, "trades": 50}
BAD = {"auc_oos": 0.40, "pnl_per_trade": -0.01, "trades": 50}


def _register(conn, version, status, metrics, trained_at):
    conn.execute(
        "INSERT INTO ml_models(version, model_type, status, metrics,"
        " params, trained_at, train_rows, artifact_path)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (version, "logreg", status, json.dumps(metrics),
         json.dumps({"horizon": ml_engine.HORIZON}), trained_at, 500, None))
    conn.commit()


def _champion_with_drift(conn, version="ML-V5-CHAMP", trained_at=2000):
    _register(conn, version, "champion",
              {**GOOD, "drift": {"drift_alert": True}}, trained_at)
    return version


def _mark_promotion_trace(conn, version, metrics):
    """Udokumentowana wcześniejsza promocja: wpis w audit_log
    (kind='ml_promotion') + flaga w metrykach modelu."""
    conn.execute(
        "INSERT INTO audit_log(kind, ok, detail, ts) VALUES (?,?,?,?)",
        ("ml_promotion", 1, json.dumps({"version": version,
                                         "promoted": True}), 1500))
    conn.commit()
    metrics["was_champion"] = True
    return metrics


def _status(conn, version):
    row = conn.execute("SELECT status FROM ml_models WHERE version=?",
                       (version,)).fetchone()
    return row["status"] if row else None


# ------------------------------------------------------- BŁĄD 1: rollback
def test_rollback_rejects_never_champion_bad_model(conn):
    """Reprodukcja audytu: AUC 0,40, strata 1%/trade, NIGDY nie był
    championem (brak śladu promocji), status 'retired' jak każdy
    odrzucony kandydat. Rollback NIE może go uczynić championem."""
    champ = _champion_with_drift(conn)
    _register(conn, "ML-V5-NEVER-CHAMP", "retired",
              {**BAD, "holdout": dict(BAD),
               "drift": {"drift_alert": False}}, trained_at=1000)
    out = ml_engine.rollback(conn)
    assert out is not None and out["rolled_back"] is False
    assert _status(conn, "ML-V5-NEVER-CHAMP") != "champion"
    assert ml_engine.current_champion(conn)["version"] == champ


def test_rollback_rejects_former_champion_failing_gate(conn):
    """Były champion (ślad promocji jest), ale bieżące metryki OOS
    nie przechodzą bramki: AUC 0,40 < 0,52 i pnl_per_trade < 0.
    Ponowna walidacja musi go odrzucić."""
    champ = _champion_with_drift(conn)
    metrics = _mark_promotion_trace(
        conn, "ML-V5-EXCHAMP-BAD",
        {**BAD, "holdout": dict(BAD), "drift": {"drift_alert": False}})
    _register(conn, "ML-V5-EXCHAMP-BAD", "retired", metrics, trained_at=1000)
    out = ml_engine.rollback(conn)
    assert out is not None and out["rolled_back"] is False
    assert _status(conn, "ML-V5-EXCHAMP-BAD") != "champion"
    assert ml_engine.current_champion(conn)["version"] == champ


def test_rollback_rejects_never_champion_even_with_good_metrics(conn):
    """Sam dobry wynik nie wystarcza: bez udokumentowanej wcześniejszej
    promocji rollback jest odrzucony (warunek (i) jest niezależny)."""
    champ = _champion_with_drift(conn)
    _register(conn, "ML-V5-GOOD-NEVER", "retired",
              {**GOOD, "holdout": dict(GOOD),
               "drift": {"drift_alert": False}}, trained_at=1000)
    out = ml_engine.rollback(conn)
    assert out is not None and out["rolled_back"] is False
    assert _status(conn, "ML-V5-GOOD-NEVER") != "champion"
    assert ml_engine.current_champion(conn)["version"] == champ


def test_rollback_restores_former_champion_passing_gate(conn):
    """Kontrola pozytywna: były champion (ślad promocji) + metryki OOS
    przechodzące bramkę -> rollback działa jak dawniej."""
    _champion_with_drift(conn)
    metrics = _mark_promotion_trace(
        conn, "ML-V5-EXCHAMP-GOOD",
        {**GOOD, "holdout": dict(GOOD), "drift": {"drift_alert": False}})
    _register(conn, "ML-V5-EXCHAMP-GOOD", "retired", metrics, trained_at=1000)
    out = ml_engine.rollback(conn)
    assert out is not None and out["rolled_back"] is True
    assert out["to"] == "ML-V5-EXCHAMP-GOOD"
    assert ml_engine.current_champion(conn)["version"] == "ML-V5-EXCHAMP-GOOD"


def test_rollback_skips_bad_candidate_and_restores_valid_one(conn):
    """Najnowszy retired jest zły i nigdy nie był championem, ale
    starszy były champion przechodzi bramkę — rollback ma pominąć
    złego kandydata i przywrócić właściwego, nie pierwszego z listy."""
    _champion_with_drift(conn)
    _register(conn, "ML-V5-NEWEST-BAD", "retired",
              {**BAD, "holdout": dict(BAD),
               "drift": {"drift_alert": False}}, trained_at=1900)
    metrics = _mark_promotion_trace(
        conn, "ML-V5-OLDER-GOOD",
        {**GOOD, "holdout": dict(GOOD), "drift": {"drift_alert": False}})
    _register(conn, "ML-V5-OLDER-GOOD", "retired", metrics, trained_at=1000)
    out = ml_engine.rollback(conn)
    assert out is not None and out["rolled_back"] is True
    assert ml_engine.current_champion(conn)["version"] == "ML-V5-OLDER-GOOD"


def test_rollback_with_frames_revalidates_on_fresh_holdout(conn, monkeypatch):
    """Ponowna walidacja na bieżących danych: były champion z dobrymi
    ZAPISANYMI metrykami, ale świeży holdout na podanych frames jest
    zły -> rollback odrzucony."""
    champ = _champion_with_drift(conn)
    metrics = _mark_promotion_trace(
        conn, "ML-V5-EXCHAMP-STALE",
        {**GOOD, "holdout": dict(GOOD), "drift": {"drift_alert": False}})
    _register(conn, "ML-V5-EXCHAMP-STALE", "retired", metrics, trained_at=1000)
    monkeypatch.setattr(ml_engine, "evaluate_holdout",
                        lambda *a, **k: dict(BAD, n_holdout=50, n_train=300))
    out = ml_engine.rollback(conn, frames=frames())
    assert out is not None and out["rolled_back"] is False
    assert ml_engine.current_champion(conn)["version"] == champ


def test_rollback_with_frames_holdout_failure_blocks(conn, monkeypatch):
    """Fail-closed także w rollbacku: wyjątek evaluate_holdout przy
    ponownej walidacji blokuje przywrócenie."""
    champ = _champion_with_drift(conn)
    metrics = _mark_promotion_trace(
        conn, "ML-V5-EXCHAMP-ERR",
        {**GOOD, "holdout": dict(GOOD), "drift": {"drift_alert": False}})
    _register(conn, "ML-V5-EXCHAMP-ERR", "retired", metrics, trained_at=1000)

    def _boom(*a, **k):
        raise RuntimeError("symulowana awaria holdoutu")

    monkeypatch.setattr(ml_engine, "evaluate_holdout", _boom)
    out = ml_engine.rollback(conn, frames=frames())
    assert out is not None and out["rolled_back"] is False
    assert ml_engine.current_champion(conn)["version"] == champ


# ------------------------------------------------- BŁĄD 2: awaria holdoutu
WF_GOOD = {"auc_oos": 0.60, "auc_train": 0.65, "trades": 50,
           "pnl_total": 0.10, "pnl_per_trade": 0.002,
           "n_oos": 200, "base_rate": 0.4,
           "fold_test_ts": [], "fold_train_ts": []}


def _mock_good_walk_forward(monkeypatch):
    monkeypatch.setattr(ml_engine, "walk_forward_pnl",
                        lambda *a, **k: dict(WF_GOOD))


def test_holdout_exception_blocks_promotion(conn, monkeypatch):
    """Walk-forward świetny, ale evaluate_holdout rzuca wyjątek:
    promocja MUSI być zablokowana (fail-closed), model zostaje
    w 'observation', championa brak."""
    _mock_good_walk_forward(monkeypatch)

    def _boom(*a, **k):
        raise RuntimeError("symulowana awaria evaluate_holdout")

    monkeypatch.setattr(ml_engine, "evaluate_holdout", _boom)
    rep = ml_engine.train_candidates(conn, frames(), force=True)
    assert rep["trained"] is True
    assert rep["promoted"] is False
    assert ml_engine.current_champion(conn) is None
    assert _status(conn, rep["challenger_version"]) == "observation"
    reason = (rep.get("promotion_reason") or "") + \
        (rep.get("challenger_rejected_reason") or "")
    assert "holdout" in reason.lower()


def test_holdout_none_blocks_promotion(conn, monkeypatch):
    """evaluate_holdout zwraca None (brak wyniku walidacji): to też
    nie jest podstawa do awansu z samego walk-forward."""
    _mock_good_walk_forward(monkeypatch)
    monkeypatch.setattr(ml_engine, "evaluate_holdout",
                        lambda *a, **k: None)
    rep = ml_engine.train_candidates(conn, frames(), force=True)
    assert rep["trained"] is True
    assert rep["promoted"] is False
    assert ml_engine.current_champion(conn) is None
    assert _status(conn, rep["challenger_version"]) == "observation"


def test_holdout_good_still_promotes(conn, monkeypatch):
    """Kontrola pozytywna: dobry walk-forward + dobry holdout =
    promocja działa (bramka nie została zaostrzona ani wyłączona)."""
    _mock_good_walk_forward(monkeypatch)
    monkeypatch.setattr(
        ml_engine, "evaluate_holdout",
        lambda *a, **k: {"auc_oos": 0.60, "pnl_per_trade": 0.002,
                         "trades": 50, "n_holdout": 50, "n_train": 300})
    rep = ml_engine.train_candidates(conn, frames(), force=True)
    assert rep["trained"] is True
    assert rep["promoted"] is True
    assert rep["promotion_metrics_source"] == "holdout"
    champ = ml_engine.current_champion(conn)
    assert champ is not None and champ["version"] == rep["challenger_version"]
