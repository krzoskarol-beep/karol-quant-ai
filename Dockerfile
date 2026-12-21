# Karol Quant AI — obraz aplikacji (paper trading).
# UWAGA: w srodowisku budowania (VM Muse) Docker jest NIEDOSTEPNY —
# plik zweryfikowany statycznie (skladnia), build do potwierdzenia na hoscie z Dockerem.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    QUANT_DB_PATH=/app/data/quant.db

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
COPY tests/ ./tests/
COPY deploy/ ./deploy/

RUN mkdir -p data reports logs

HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
    CMD python healthcheck.py || exit 1

# Domyslnie: pojedynczy cykl; harmonogram w docker-compose (usluga cycle).
CMD ["python", "run_cycle.py"]
