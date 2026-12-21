"""Etap 10 audytu: infrastruktura — migracje wersjonowane, backup+zweryfikowany
restore, monitoring CPU/RAM, pliki infra (pyproject/Docker/CI/env),
health check, logowanie z rotacją."""
import os
import sqlite3
import tomllib

import yaml

import auditor
import config
import db
import healthcheck
import migrate

BASE = config.BASE_DIR


def test_infra_files_parse():
    with open(os.path.join(BASE, "pyproject.toml"), "rb") as fh:
        pp = tomllib.load(fh)
    assert pp["project"]["name"] == "karol-quant-ai"
    assert "scikit-learn" in " ".join(pp["project"]["dependencies"])
    with open(os.path.join(BASE, "docker-compose.yml")) as fh:
        dc = yaml.safe_load(fh)
    assert {"cycle", "api", "stream"} <= set(dc["services"])
    with open(os.path.join(BASE, ".github/workflows/ci.yml")) as fh:
        ci = yaml.safe_load(fh)
    assert "test" in ci["jobs"]
    docker = open(os.path.join(BASE, "Dockerfile")).read()
    assert "FROM python:3.12" in docker and "HEALTHCHECK" in docker
    env = open(os.path.join(BASE, ".env.example")).read()
    assert "QUANT_API_TOKEN" in env and "QUANT_DB_PATH" in env


def test_requirements_pinned():
    for line in open(os.path.join(BASE, "requirements.txt")):
        line = line.strip()
        if line and not line.startswith("#"):
            assert "==" in line, f"nieprzypięta zależność: {line}"


def test_migrations_fresh_db(conn):
    st = migrate.schema_status(conn)
    assert st["pending"] == []
    assert st["applied"] == [v for v, _, _ in db.MIGRATIONS]


def test_migration_upgrade_preserves_data(tmp_path):
    path = str(tmp_path / "old.db")
    conn = db.connect(path)
    conn.executescript(db.SCHEMA)  # stara baza: tylko schemat bazowy
    conn.execute("INSERT INTO portfolios(id, kind, name, family, version, params,"
                 " risk_rules, initial_capital, cash, created_at) VALUES "
                 "('p1','main','P1','MOM','v1','{}','{}',1000,1000,1)")
    conn.commit()
    conn.close()
    res = migrate.apply_migrations(path)
    assert res["pending_after"] == []
    conn2 = db.connect(path)
    assert conn2.execute("SELECT COUNT(*) c FROM portfolios").fetchone()["c"] == 1
    # tabele z migracji istnieją po upgrade
    assert conn2.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"] == 0
    conn2.close()


def test_backup_and_verified_restore(conn, tmp_path):
    conn.execute("INSERT INTO portfolios(id, kind, name, family, version, params,"
                 " risk_rules, initial_capital, cash, created_at) VALUES "
                 "('bp','main','BP','MOM','v1','{}','{}',5000,5000,1)")
    conn.commit()
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("portfolios", "trades", "decisions", "candles", "orders")}
    backup = auditor.make_backup(conn, str(tmp_path / "bak.db"))
    restored = auditor.restore_backup(backup, str(tmp_path / "restored.db"))
    ver = auditor.verify_restore(restored, counts)
    assert ver["ok"] is True and ver["integrity"] == "ok"
    assert ver["counts"] == counts


def test_diagnostics_cpu_ram(conn):
    d = auditor.diagnostics(conn)
    assert d["cpu_percent"] is not None
    assert d["ram_total_gb"] > 0 and 0 <= d["ram_percent"] <= 100
    assert d["backup_ok"] is True


def test_healthcheck_ok(tmp_path, monkeypatch):
    path = str(tmp_path / "h.db")
    c = db.connect(path)
    db.init_db(c)
    c.close()
    monkeypatch.setattr(config, "DB_PATH", path)
    out = healthcheck.check()
    assert out["ok"] is True and out["checks"]["portfolios"] == 0


def test_logconfig_creates_rotating_log(tmp_path, monkeypatch):
    import importlib
    import logconfig
    monkeypatch.setattr(config, "LOGS_DIR", str(tmp_path))
    logconfig._configured = False
    log = logconfig.setup()
    log.error("test błędu infrastruktury")
    for h in log.handlers:
        h.flush()
    assert (tmp_path / "quant.log").exists()
