#!/usr/bin/env bash
# 卸载 clash-wifi-guard，并尽最大努力恢复 Wi-Fi 自动连接设置
set -euo pipefail

DATA_DIR="$HOME/.local/share/clash-wifi-guard"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"

systemctl --user disable --now clash-wifi-guard.service 2>/dev/null || true
if [[ -f "$DATA_DIR/clash_wifi_guard.py" ]]; then
    python3 "$DATA_DIR/clash_wifi_guard.py" restore || true
fi
rm -f "$UNIT_DIR/clash-wifi-guard.service"
systemctl --user daemon-reload
rm -rf "$DATA_DIR"

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/clash-wifi-guard"
rm -rf "$STATE_DIR"

echo "已卸载 clash-wifi-guard。"
