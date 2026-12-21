"""Etap 12 audytu: smoke test soak testu — jedna pełna iteracja na
odizolowanej bazie przechodzi wszystkie niezmienniki (audyt księgowy 112
portfeli, brak ujemnej gotówki, brak sierot, integralność)."""
import numpy as np

import soak_test


def test_soak_single_iteration_invariants(conn):
    rng = np.random.default_rng(7)
    rec = soak_test.run_iteration(conn, 1, rng)
    assert rec["ok"] is True
    assert rec["invariants"]["audit_ok"] is True
    assert rec["invariants"]["negative_cash"] == 0
    assert rec["invariants"]["orphan_fills"] == 0
    assert rec["invariants"]["integrity"] == "ok"
    assert rec["ops"] > 0


def test_soak_crash_iteration_survives(conn):
    rng = np.random.default_rng(11)
    rec = soak_test.run_iteration(conn, 49, rng)  # 49 % 50 == 49 -> flash crash BTC
    assert rec["crash_injected"] is True
    assert rec["invariants"]["integrity"] == "ok"
    assert rec["invariants"]["negative_cash"] == 0
