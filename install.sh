#!/bin/bash
# Installs the Smith Mountain Lake display on a Raspberry Pi (Raspberry Pi OS with desktop).
# Run from the folder that holds lakewatch.py:   bash install.sh
set -e

APP_DIR="$HOME/lakewatch"
ME="$(whoami)"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "==> Copying program to $APP_DIR"
mkdir -p "$APP_DIR"
if [ "$SRC_DIR" != "$APP_DIR" ]; then
  cp "$SRC_DIR/lakewatch.py" "$APP_DIR/"
  [ -f "$SRC_DIR/update.sh" ] && cp "$SRC_DIR/update.sh" "$APP_DIR/"
fi
[ -f "$APP_DIR/update.sh" ] && chmod +x "$APP_DIR/update.sh"

echo "==> Creating background service (starts at boot, restarts if it ever stops)"
sudo tee /etc/systemd/system/lakewatch.service >/dev/null <<EOF
[Unit]
Description=Smith Mountain Lake level display
After=network-online.target
Wants=network-online.target

[Service]
User=$ME
WorkingDirectory=$APP_DIR
ExecStart=/usr/bin/python3 $APP_DIR/lakewatch.py
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now lakewatch.service

echo "==> Writing full-screen browser launcher"
BROWSER="$(command -v chromium-browser || command -v chromium || true)"
if [ -z "$BROWSER" ]; then
  sudo apt-get update && sudo apt-get install -y chromium || sudo apt-get install -y chromium-browser
  BROWSER="$(command -v chromium-browser || command -v chromium)"
fi
cat > "$APP_DIR/kiosk.sh" <<EOF
#!/bin/bash
# wait for the display program to answer, then open it full screen
for i in \$(seq 1 60); do
  curl -s -o /dev/null http://localhost:8080/ && break
  sleep 2
done
exec "$BROWSER" --kiosk --noerrdialogs --disable-infobars --no-first-run \\
  --password-store=basic --disable-session-crashed-bubble \\
  --overscroll-history-navigation=0 --disable-pinch \\
  --check-for-update-interval=31536000 http://localhost:8080/
EOF
chmod +x "$APP_DIR/kiosk.sh"

echo "==> Starting the browser automatically when the desktop loads"
if command -v labwc >/dev/null 2>&1; then
  mkdir -p "$HOME/.config/labwc"
  touch "$HOME/.config/labwc/autostart"
  grep -q "lakewatch/kiosk.sh" "$HOME/.config/labwc/autostart" || \
    echo "$APP_DIR/kiosk.sh &" >> "$HOME/.config/labwc/autostart"
else
  mkdir -p "$HOME/.config/autostart"
  cat > "$HOME/.config/autostart/lakewatch-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Lake display
Exec=$APP_DIR/kiosk.sh
EOF
fi

echo "==> Keeping the screen from going to sleep"
if command -v raspi-config >/dev/null 2>&1; then
  sudo raspi-config nonint do_blanking 1 || true
fi

echo
echo "Done. Current status:"
sleep 5
curl -s http://localhost:8080/api/status || echo "(not answering yet; give it a minute)"
echo
echo "Reboot to see the display:  sudo reboot"
