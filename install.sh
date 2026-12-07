#!/usr/bin/env bash
# 安装 clash-wifi-guard 为用户级 systemd 服务（不需要 root）
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="$HOME/.local/share/clash-wifi-guard"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

if [[ ! -f "$HERE/clash_wifi_guard.py" ]]; then
    echo "找不到 $HERE/clash_wifi_guard.py" >&2
    exit 1
fi

mkdir -p "$DATA_DIR" "$UNIT_DIR"
install -m 755 "$HERE/clash_wifi_guard.py" "$DATA_DIR/clash_wifi_guard.py"
install -m 644 "$HERE/clash-wifi-guard.service" "$UNIT_DIR/clash-wifi-guard.service"
[[ -f "$HERE/README.md" ]] && install -m 644 "$HERE/README.md" "$DATA_DIR/README.md"

# 在非交互 shell 里也能操作 user manager
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"

systemctl --user daemon-reload
systemctl --user enable clash-wifi-guard.service
systemctl --user restart clash-wifi-guard.service

echo
systemctl --user --no-pager --full status clash-wifi-guard.service || true
echo
echo "安装完成。查看日志: journalctl --user -u clash-wifi-guard -f"
echo "查看状态: python3 $DATA_DIR/clash_wifi_guard.py status"
