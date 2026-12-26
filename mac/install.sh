#!/usr/bin/env bash
# Instalador unico para macOS (se ejecuta una sola vez dentro de la carpeta del proyecto).
# Descarga sync.sh, actualiza todo el codigo desde GitHub y deja listos Start-Mac.command y Stop-Mac.command.

set -euo pipefail

APP_DIR="$(pwd)"
RAW_BASE="https://raw.githubusercontent.com/toneti1/ai-sales-crm-demo/main"

if [ ! -d "$APP_DIR/dashboard" ] && [ ! -f "$APP_DIR/integrate.py" ]; then
  echo "AVISO: No parece la carpeta del proyecto ($APP_DIR)."
  echo "Abre Terminal dentro de la carpeta descomprimida del CRM (ej: cd ~/Downloads/crm-demo) y vuelve a ejecutar este comando."
  exit 1
fi

mkdir -p "$APP_DIR/mac"
echo "Descargando actualizador de macOS..."
curl -fsSL "$RAW_BASE/mac/sync.sh" -o "$APP_DIR/mac/sync.sh"
chmod +x "$APP_DIR/mac/sync.sh"

echo "Actualizando proyecto desde GitHub..."
"$APP_DIR/mac/sync.sh"

chmod +x "$APP_DIR/Start-Mac.command" "$APP_DIR/Stop-Mac.command" "$APP_DIR/mac/sync.sh" 2>/dev/null || true
xattr -dr com.apple.quarantine "$APP_DIR/Start-Mac.command" "$APP_DIR/Stop-Mac.command" "$APP_DIR/mac/sync.sh" 2>/dev/null || true

echo ""
echo "Listo. Ya tienes Start-Mac.command y Stop-Mac.command en: $APP_DIR"
echo "A partir de ahora haz doble clic en Start-Mac.command (se auto-actualiza en cada arranque)."
