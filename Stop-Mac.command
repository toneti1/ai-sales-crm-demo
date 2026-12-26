#!/usr/bin/env bash
# Detiene el servidor local y el tunnel cloudflared lanzados por Start-Mac.command.

set -u

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
STOPPED=0

for pf in "$APP_DIR/.server.pid" "$APP_DIR/.tunnel.pid"; do
  if [ -f "$pf" ]; then
    PID="$(cat "$pf" 2>/dev/null || true)"
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
      kill "$PID" 2>/dev/null || true
      STOPPED=1
    fi
    rm -f "$pf"
  fi
done

if command -v lsof >/dev/null 2>&1; then
  PORT_PIDS="$(lsof -ti :8000 2>/dev/null || true)"
  if [ -n "$PORT_PIDS" ]; then
    kill $PORT_PIDS 2>/dev/null || true
    STOPPED=1
  fi
fi

if [ "$STOPPED" -eq 1 ]; then
  echo "CRM demo detenido."
  osascript -e 'display dialog "CRM demo y tunnel Cloudflare detenidos." with title "CRM demo" buttons {"OK"} default button "OK"' >/dev/null 2>&1 || true
else
  echo "No habia ningun servidor activo."
  osascript -e 'display dialog "No habia ningun servidor de CRM demo activo." with title "CRM demo" buttons {"OK"} default button "OK"' >/dev/null 2>&1 || true
fi
