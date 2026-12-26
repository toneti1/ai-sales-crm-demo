#!/usr/bin/env bash
# CRM demo launcher para macOS: auto-sync desde GitHub + server local + tunnel cloudflared.
# Doble clic en Finder (o ejecutar desde Terminal).

set -u

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

SERVER_PID_FILE="$APP_DIR/.server.pid"
TUNNEL_PID_FILE="$APP_DIR/.tunnel.pid"
SERVER_LOG="$APP_DIR/server.log"
TUNNEL_LOG="$APP_DIR/tunnel.log"
URL_FILE="$APP_DIR/url.txt"
ENV_FILE="$APP_DIR/.env"
CF_BIN="$APP_DIR/mac/cloudflared"

notify() {
  local title="$1"
  local msg="$2"
  osascript -e "display dialog $(printf '%s' "$msg" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))') with title $(printf '%s' "$title" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))') buttons {\"OK\"} default button \"OK\"" >/dev/null 2>&1 || true
}

# 0. Verificar python3
if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: python3 no encontrado. Instala Command Line Tools (xcode-select --install) o Python 3."
  notify "CRM demo" "No se encontro python3. Instala Python 3 o ejecuta 'xcode-select --install' en Terminal."
  exit 1
fi

# 1. Leer o generar DASHBOARD_TOKEN en .env (nunca hardcodeado en el repo)
DASHBOARD_TOKEN=""
if [ -f "$ENV_FILE" ]; then
  DASHBOARD_TOKEN="$(grep -E '^[[:space:]]*DASHBOARD_TOKEN=' "$ENV_FILE" | head -n 1 | sed -E 's/^[[:space:]]*DASHBOARD_TOKEN=//; s/^["'\'']//; s/["'\'']$//' | tr -d '\r')"
fi
if [ -z "$DASHBOARD_TOKEN" ]; then
  DASHBOARD_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  printf "\nDASHBOARD_TOKEN=%s\n" "$DASHBOARD_TOKEN" >> "$ENV_FILE"
fi
export DASHBOARD_TOKEN
export DASHBOARD_ALLOW_REMOTE="1"

# 2. Parar instancias previas
for pf in "$SERVER_PID_FILE" "$TUNNEL_PID_FILE"; do
  if [ -f "$pf" ]; then
    OLD_PID="$(cat "$pf" 2>/dev/null || true)"
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
      kill "$OLD_PID" 2>/dev/null || true
    fi
    rm -f "$pf"
  fi
done
if command -v lsof >/dev/null 2>&1; then
  PORT_PIDS="$(lsof -ti :8000 2>/dev/null || true)"
  if [ -n "$PORT_PIDS" ]; then
    kill $PORT_PIDS 2>/dev/null || true
  fi
fi
sleep 1
rm -f "$TUNNEL_LOG" "$SERVER_LOG" "$URL_FILE"

# 3. Sincronizar codigo desde GitHub (si falla, usa copia local)
if [ -x "$APP_DIR/mac/sync.sh" ]; then
  echo "Sincronizando ultima version desde GitHub..."
  "$APP_DIR/mac/sync.sh" || true
fi

# 4. Detectar Chrome/Chromium en macOS para el scraper (Puppeteer)
if [ -z "${PUPPETEER_EXECUTABLE_PATH:-}" ]; then
  for candidate in \
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
    "/Applications/Chromium.app/Contents/MacOS/Chromium" \
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser" \
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
  do
    if [ -x "$candidate" ]; then
      export PUPPETEER_EXECUTABLE_PATH="$candidate"
      break
    fi
  done
fi

# 5. Localizar o descargar cloudflared para macOS (arm64 o amd64)
CF_CMD=""
if [ -x "$CF_BIN" ]; then
  CF_CMD="$CF_BIN"
elif command -v cloudflared >/dev/null 2>&1; then
  CF_CMD="$(command -v cloudflared)"
else
  echo "Descargando cloudflared para macOS..."
  mkdir -p "$APP_DIR/mac"
  ARCH="$(uname -m)"
  if [ "$ARCH" = "arm64" ]; then
    CF_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-arm64.tgz"
  else
    CF_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-amd64.tgz"
  fi
  TMP_CF="$(mktemp -d "${TMPDIR:-/tmp}/cf-dl.XXXXXX")"
  if curl -fsSL "$CF_URL" -o "$TMP_CF/cf.tgz" && tar -xzf "$TMP_CF/cf.tgz" -C "$TMP_CF" && [ -f "$TMP_CF/cloudflared" ]; then
    mv "$TMP_CF/cloudflared" "$CF_BIN"
    chmod +x "$CF_BIN"
    xattr -dr com.apple.quarantine "$CF_BIN" 2>/dev/null || true
    CF_CMD="$CF_BIN"
  fi
  rm -rf "$TMP_CF"
fi

# 6. Arrancar server local en segundo plano
nohup python3 "$APP_DIR/dashboard/server.py" > "$SERVER_LOG" 2>&1 &
SERVER_PID=$!
echo "$SERVER_PID" > "$SERVER_PID_FILE"
sleep 2

if ! kill -0 "$SERVER_PID" 2>/dev/null; then
  echo "ERROR: El servidor no pudo arrancar. Revisa $SERVER_LOG"
  notify "CRM demo" "El servidor local no pudo arrancar. Revisa server.log."
  exit 1
fi

echo "Server local activo: http://127.0.0.1:8000"

# 7. Arrancar tunnel cloudflared en segundo plano
if [ -z "$CF_CMD" ]; then
  LOCAL_URL="http://127.0.0.1:8000/?token=$DASHBOARD_TOKEN"
  open "$LOCAL_URL" 2>/dev/null || true
  notify "CRM demo" "Servidor local abierto en $LOCAL_URL (no se pudo descargar cloudflared para URL publica)."
  exit 0
fi

nohup "$CF_CMD" tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8000 > "$TUNNEL_LOG" 2>&1 &
TUNNEL_PID=$!
echo "$TUNNEL_PID" > "$TUNNEL_PID_FILE"

echo "Esperando URL publica de Cloudflare..."
URL=""
for _ in $(seq 1 30); do
  sleep 2
  if [ -f "$TUNNEL_LOG" ]; then
    URL="$(grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' "$TUNNEL_LOG" | head -n 1 || true)"
    if [ -n "$URL" ]; then
      break
    fi
  fi
  if ! kill -0 "$TUNNEL_PID" 2>/dev/null; then
    break
  fi
done

if [ -n "$URL" ]; then
  SHARE_URL="$URL/?token=$DASHBOARD_TOKEN"
  printf "%s\n" "$SHARE_URL" > "$URL_FILE"
  printf "%s" "$SHARE_URL" | pbcopy 2>/dev/null || true
  open "$SHARE_URL" 2>/dev/null || true
  echo ""
  echo "URL PUBLICA (copiada al portapapeles):"
  echo "  $SHARE_URL"
  echo ""
  echo "Para apagar: doble clic en Stop-Mac.command"
  notify "CRM demo" "URL publica copiada al portapapeles y guardada en url.txt:

$SHARE_URL

Si no abre a la primera, espera 30 segundos y recarga.
Para apagar: doble clic en Stop-Mac.command."
else
  LOCAL_URL="http://127.0.0.1:8000/?token=$DASHBOARD_TOKEN"
  open "$LOCAL_URL" 2>/dev/null || true
  echo "No se obtuvo URL publica. Revisa $TUNNEL_LOG"
  notify "CRM demo" "No se pudo crear el tunnel publico (revisa conexion o VPN). Dashboard local abierto en:

$LOCAL_URL"
fi
