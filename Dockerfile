# Karol Quant AI — obraz aplikacji (paper trading).
# UWAGA: w srodowisku budowania (VM Muse) Docker jest NIEDOSTEPNY —
# plik zweryfikowany statycznie (skladnia + spojnosc sciezek z api.py),
# a build frontendu zweryfikowany lokalnie (npm ci + npm run build);
# pelny `docker build` do potwierdzenia na hoscie z Dockerem.

# --- Etap 1: build frontendu (React+Vite) -------------------------------
# vite.config.ts: build.outDir = "dist", assetsDir = "assets"
# -> artefakty: frontend/dist/index.html + frontend/dist/assets/*
FROM node:20-slim AS frontend-build
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Etap 2: aplikacja Python -------------------------------------------
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    QUANT_DB_PATH=/app/data/quant.db

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
COPY tests/ ./tests/
COPY deploy/ ./deploy/

# Zbudowany frontend dokladnie tam, gdzie szuka go api.py:
#   FRONTEND_DIST = <BASE_DIR>/frontend/dist  (index.html + mount /assets)
COPY --from=frontend-build /frontend/dist ./frontend/dist

RUN mkdir -p data reports logs

HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
    CMD python healthcheck.py || exit 1

# Domyslnie: pojedynczy cykl; harmonogram w docker-compose (usluga cycle).
CMD ["python", "run_cycle.py"]
