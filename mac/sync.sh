#!/usr/bin/env bash
# Sincroniza el codigo de la app desde GitHub (solo codigo; jamas datos locales).
# Lo llama Start-Mac.command antes de arrancar el server. Si falla, sigue con la copia local.

set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SYNC_URL="https://github.com/toneti1/ai-sales-crm-demo/archive/refs/heads/main.zip"
LOG_FILE="$APP_DIR/sync.log"

log_sync() {
  printf "%s  %s\n" "$(date '+%Y-%m-%d %H:%M:%S')" "$1" >> "$LOG_FILE" 2>/dev/null || true
}

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/crm-demo-sync.XXXXXX")"
TMP_ZIP="$TMP_DIR/repo.zip"
trap 'rm -rf "$TMP_DIR"' EXIT

if ! curl -fsSL --max-time 45 "$SYNC_URL" -o "$TMP_ZIP"; then
  log_sync "FAIL  descarga fallida (se usa la copia local)"
  exit 0
fi

if ! unzip -q "$TMP_ZIP" -d "$TMP_DIR/extracted"; then
  log_sync "FAIL  unzip fallido (se usa la copia local)"
  exit 0
fi

SRC_ROOT="$(find "$TMP_DIR/extracted" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [ -z "$SRC_ROOT" ] || [ ! -d "$SRC_ROOT" ]; then
  log_sync "FAIL  archivo descargado vacio (se usa la copia local)"
  exit 0
fi

# Codigo: se reemplaza entero.
# NO se tocan: unified_leads.json, generated_landing_pages/, lead-finder/leads.json,
# seen.json, .env, node_modules/, ni mac/cloudflared.
for f in \
  "dashboard/__init__.py" \
  "dashboard/auth.py" \
  "dashboard/server.py" \
  "dashboard/repository.py" \
  "dashboard/validation.py" \
  "dashboard/pipeline_service.py" \
  "dashboard/index.html" \
  "integrate.py" \
  "run_pipeline.py" \
  "Start-Mac.command" \
  "Stop-Mac.command" \
  "mac/sync.sh"
do
  if [ -f "$SRC_ROOT/$f" ]; then
    mkdir -p "$APP_DIR/$(dirname "$f")"
    cp -f "$SRC_ROOT/$f" "$APP_DIR/$f"
  fi
done

chmod +x "$APP_DIR/Start-Mac.command" "$APP_DIR/Stop-Mac.command" "$APP_DIR/mac/sync.sh" 2>/dev/null || true

for d in \
  "frontend/dist" \
  "generator/sales_assistant_generator" \
  "lead-finder/dist"
do
  if [ -d "$SRC_ROOT/$d" ]; then
    rm -rf "$APP_DIR/$d"
    mkdir -p "$APP_DIR/$(dirname "$d")"
    cp -R "$SRC_ROOT/$d" "$APP_DIR/$d"
  fi
done

VER="?"
if [ -f "$SRC_ROOT/VERSION.txt" ]; then
  VER="$(head -n 1 "$SRC_ROOT/VERSION.txt" | tr -d '\r\n')"
  cp -f "$SRC_ROOT/VERSION.txt" "$APP_DIR/VERSION.txt"
fi

log_sync "OK  version $VER"
