#!/bin/bash
# Zarządzanie usługą strumienia Karol Quant AI (start/stop/status).
# Działa bez systemd (w tej VM brak user bus); alternatywa: deploy/*.service.
cd "$(dirname "$0")"
PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"
PID_FILE="logs/stream.pid"
case "$1" in
  start)
    if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      echo "już działa (pid $(cat "$PID_FILE"))"; exit 0
    fi
    mkdir -p logs
    nohup "$PY" run_stream.py >> logs/stream.log 2>&1 &
    echo "wystartowano, pid $!"
    ;;
  stop)
    if [ -f "$PID_FILE" ]; then kill "$(cat "$PID_FILE")" && echo "zatrzymano"; else echo "brak pid"; fi
    ;;
  status)
    if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
      echo "działa (pid $(cat "$PID_FILE"))"; cat logs/stream_heartbeat.json 2>/dev/null
    else echo "nie działa"; fi
    ;;
  *) echo "użycie: $0 start|stop|status"; exit 1;;
esac
