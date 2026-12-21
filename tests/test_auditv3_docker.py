"""Audyt v3 (P7): Dockerfile wieloetapowy — frontend MUSI trafić do obrazu.

Weryfikacja STATYCZNA (Docker niedostępny w VM): składnia etapów,
spójność ścieżki COPY --from z miejscem, którego szuka api.py
(FRONTEND_DIST = frontend/dist, mount /assets z frontend/dist/assets),
oraz sensowność usług docker-compose. Sam build frontendu zweryfikowano
lokalnie: npm ci + npm run build -> dist/index.html + dist/assets/*.
"""
import os

import yaml

import api
import config

BASE = config.BASE_DIR


def test_dockerfile_multistage_frontend():
    docker = open(os.path.join(BASE, "Dockerfile")).read()
    assert "FROM node:20" in docker and "AS frontend-build" in docker
    assert "npm ci" in docker and "npm run build" in docker
    assert "FROM python:3.12" in docker
    # artefakt ląduje dokładnie w FRONTEND_DIST z api.py
    rel = os.path.relpath(api.FRONTEND_DIST, BASE).replace(os.sep, "/")
    assert rel == "frontend/dist"
    assert f"COPY --from=frontend-build /frontend/dist ./{rel}" in docker
    # kolejność etapów: node przed pythonem
    assert docker.index("FROM node:20") < docker.index("FROM python:3.12")


def test_compose_services_sensible():
    with open(os.path.join(BASE, "docker-compose.yml")) as fh:
        dc = yaml.safe_load(fh)
    services = dc["services"]
    assert {"cycle", "api", "stream"} <= set(services)
    assert "run_cycle.py" in str(services["cycle"]["command"])
    assert "api.py" in str(services["api"]["command"])
    assert "run_stream.py" in str(services["stream"]["command"])
    assert "8787:8787" in [str(p) for p in services["api"]["ports"]]
