#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""clash-wifi-guard

当 Clash Verge 的 TUN 模式或系统代理开启时，把已保存的 Wi-Fi 连接设为
autoconnect=no，阻止 NetworkManager 自动切换到其它已保存网络。

- 当前 Wi-Fi 连接保持不断开；
- 手动连接/切换网络不受影响（本程序从不主动断开连接）；
- TUN / 系统代理关闭后，恢复原来的 autoconnect 设置；
- 状态持久化，程序重启/崩溃后仍能正确恢复。
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

APP = "clash-wifi-guard"
VERSION = "1.0.0"

HOME = Path.home()
UID = os.getuid()

STATE_ROOT = Path(os.environ.get("XDG_STATE_HOME") or (HOME / ".local" / "state"))
STATE_DIR = STATE_ROOT / APP
STATE_FILE = STATE_DIR / "state.json"
LOCK_FILE = STATE_DIR / "guard.lock"

# Clash Verge Rev 的数据目录（不同版本可能不同）
VERGE_DATA_DIRS = [
    HOME / ".local/share/io.github.clash-verge-rev.clash-verge-rev",
    HOME / ".config/clash-verge",
    HOME / ".config/clash-verge-rev",
    HOME / ".config/io.github.clash-verge-rev.clash-verge-rev",
]

# mihomo 的外部控制 unix socket（Clash Verge 的 service 模式 / 普通模式）
MIHOMO_SOCKETS = [
    f"/run/clash-verge-service/users/{UID}/verge-mihomo.sock",
    str(HOME / ".local/share/io.github.clash-verge-rev.clash-verge-rev/verge-mihomo.sock"),
    str(HOME / ".config/clash-verge/verge-mihomo.sock"),
]

POLL_SECONDS = 2.0          # 轮询间隔
DEACTIVATE_TICKS = 2        # 连续多少次检测不到代理才恢复，避免切换时抖动
ENFORCE_EVERY = 5           # 保护期间每 N 次轮询复查一次
NMCLI_ENV = {"LC_ALL": "C", "LANG": "C"}

_stop = False


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def run_cmd(cmd, timeout: float = 15.0, extra_env: Optional[dict] = None):
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, env=env, check=False
    )


def nmcli(*args, timeout: float = 20.0, check: bool = True):
    p = run_cmd(["nmcli", *args], timeout=timeout, extra_env=NMCLI_ENV)
    if check and p.returncode != 0:
        msg = (p.stderr or p.stdout).strip()
        raise RuntimeError(f"nmcli {' '.join(args)} 失败: {msg}")
    return p


def unix_http_get(sock_path: str, request_path: str, timeout: float = 1.5) -> str:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        req = (
            f"GET {request_path} HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Accept: application/json\r\n"
            "Connection: close\r\n\r\n"
        )
        s.sendall(req.encode("utf-8"))
        chunks = []
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
    finally:
        s.close()

    raw = b"".join(chunks)
    head, sep, body = raw.partition(b"\r\n\r\n")
    if not sep:
        raise RuntimeError("无效的 HTTP 响应")
    status_line = head.split(b"\r\n", 1)[0]
    if b" 200 " not in status_line + b" ":
        raise RuntimeError(status_line.decode("utf-8", "replace"))
    return body.decode("utf-8", "replace")


# --------------------------------------------------------------------------
# 代理状态检测
# --------------------------------------------------------------------------

def mihomo_tun_enabled() -> Optional[bool]:
    """通过 mihomo API 读取 tun.enable；没有可用 socket 时返回 None。"""
    for path in MIHOMO_SOCKETS:
        if not os.path.exists(path):
            continue
        try:
            data = json.loads(unix_http_get(path, "/configs"))
        except Exception:
            continue
        return bool((data.get("tun") or {}).get("enable"))
    return None


def find_tun_interface() -> Optional[str]:
    """查找处于启用状态的 tun/tap 接口（mihomo TUN 会创建 tun 设备）。"""
    net = Path("/sys/class/net")
    try:
        entries = list(net.iterdir())
    except OSError:
        return None
    for entry in entries:
        try:
            if not (entry / "tun_flags").exists():
                continue
            try:
                operstate = (entry / "operstate").read_text().strip()
            except OSError:
                operstate = "unknown"
            if operstate == "down":
                continue
            return entry.name
        except OSError:
            continue
    return None


def read_verge_flags():
    """读取 Clash Verge 自身的开关（仅作兜底）。"""
    for d in VERGE_DATA_DIRS:
        f = d / "verge.yaml"
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        tun = re.search(r"(?m)^\s*enable_tun_mode:\s*(true|false)\s*$", text)
        proxy = re.search(r"(?m)^\s*enable_system_proxy:\s*(true|false)\s*$", text)
        return (
            bool(tun and tun.group(1) == "true"),
            bool(proxy and proxy.group(1) == "true"),
        )
    return (None, None)


def gsettings_proxy_mode() -> Optional[str]:
    """GNOME 系统代理模式：none / manual / auto；无法读取时返回 None。"""
    try:
        p = run_cmd(["gsettings", "get", "org.gnome.system.proxy", "mode"], timeout=5)
    except Exception:
        return None
    if p.returncode != 0:
        return None
    value = p.stdout.strip().strip("'\"")
    return value or None


def detect():
    tun_api = mihomo_tun_enabled()
    tun_iface = find_tun_interface()
    verge_tun, verge_proxy = read_verge_flags()
    proxy_mode = gsettings_proxy_mode()

    tun = bool(tun_api) or (tun_iface is not None)
    tun_sources = []
    if tun_api:
        tun_sources.append("mihomo API")
    if tun_iface:
        tun_sources.append(f"接口 {tun_iface}")
    if not tun_sources and verge_tun:
        tun_sources.append("verge.yaml")

    if proxy_mode is not None:
        proxy = proxy_mode in ("manual", "auto")
        proxy_source = f"gsettings={proxy_mode}"
    else:
        proxy = bool(verge_proxy)
        proxy_source = f"verge.yaml={verge_proxy}"

    return {
        "tun": tun,
        "tun_source": ", ".join(tun_sources) if tun_sources else "-",
        "proxy": proxy,
        "proxy_source": proxy_source,
        "proxy_mode": proxy_mode,
    }


# --------------------------------------------------------------------------
# NetworkManager 操作
# --------------------------------------------------------------------------

@dataclass
class WifiConn:
    uuid: str
    name: str
    autoconnect: bool


def list_wifi_connections():
    p = nmcli("-t", "-f", "UUID", "connection", "show")
    uuids = [line.strip() for line in p.stdout.splitlines() if line.strip()]
    result = []
    for uuid in uuids:
        q = nmcli(
            "-g", "connection.id,connection.type,connection.autoconnect",
            "connection", "show", uuid, check=False,
        )
        if q.returncode != 0:
            continue
        values = q.stdout.splitlines()
        if len(values) < 3:
            continue
        name, ctype, autoconnect = values[0], values[1].strip(), values[2].strip()
        if ctype != "802-11-wireless":
            continue
        result.append(WifiConn(uuid, name, autoconnect == "yes"))
    return result


def active_wifi_uuid() -> Optional[str]:
    """当前处于活动状态的 Wi-Fi 连接的 UUID。"""
    p = nmcli("-t", "-f", "UUID,TYPE", "connection", "show", "--active", check=False)
    if p.returncode != 0:
        return None
    for line in p.stdout.splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[1].strip() == "802-11-wireless":
            return parts[0].strip()
    return None


def get_autoconnect(uuid: str) -> Optional[bool]:
    """返回 yes/no；连接已不存在返回 None；其它错误抛出异常。"""
    q = nmcli("-g", "connection.autoconnect", "connection", "show", uuid, check=False)
    if q.returncode != 0:
        err = (q.stderr or q.stdout).strip()
        low = err.lower()
        if "unknown connection" in low or "no such" in low or "not found" in low:
            return None
        raise RuntimeError(err or f"读取 {uuid} 失败")
    value = q.stdout.strip()
    if value == "yes":
        return True
    if value == "no":
        return False
    return None


def set_autoconnect(uuid: str, enabled: bool) -> None:
    nmcli(
        "connection", "modify", uuid,
        "connection.autoconnect", "yes" if enabled else "no",
    )


# --------------------------------------------------------------------------
# 状态文件
# --------------------------------------------------------------------------

def save_state(active: bool, snapshot: Dict[str, bool],
               current: Optional[str] = None) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = {
        "version": 1,
        "active": bool(active),
        "snapshot": {str(k): bool(v) for k, v in snapshot.items()},
        "current": current,
        "updated": int(time.time()),
    }
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_FILE)


def load_state():
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, {}, None
    except Exception as exc:  # 状态文件损坏时不要让服务起不来
        log(f"状态文件读取失败，忽略: {exc}")
        return False, {}, None
    snapshot = {}
    for k, v in (data.get("snapshot") or {}).items():
        snapshot[str(k)] = bool(v)
    current = data.get("current")
    return bool(data.get("active")), snapshot, (str(current) if current else None)


def acquire_lock():
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    fh = open(LOCK_FILE, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    fh.seek(0)
    fh.truncate()
    fh.write(f"{os.getpid()}\n")
    fh.flush()
    return fh


def forced_state() -> Optional[bool]:
    """测试用：WIFI_GUARD_FORCE=1/0 强制视为开启/关闭。"""
    value = os.environ.get("WIFI_GUARD_FORCE", "").strip().lower()
    if value in ("1", "true", "on", "active", "yes"):
        return True
    if value in ("0", "false", "off", "inactive", "no"):
        return False
    return None


# --------------------------------------------------------------------------
# 主逻辑
# --------------------------------------------------------------------------

class Guard:
    def __init__(self, dry_run: bool = False):
        self.dry_run = dry_run
        self.active = False
        self.snapshot: Dict[str, bool] = {}
        self.current_uuid: Optional[str] = None
        self.inactive_ticks = 0
        self.ticks = 0

        active, snapshot, current = load_state()
        if active:
            self.active = True
            self.snapshot = snapshot
            self.current_uuid = current
            log(f"恢复上次的保护状态：记录 {len(snapshot)} 个 Wi-Fi 配置")

    # ---- 激活 ----
    def activate(self, detection) -> None:
        conns = list_wifi_connections()
        snapshot = {c.uuid: c.autoconnect for c in conns}
        current = active_wifi_uuid()
        reason = "TUN 模式" if detection["tun"] else "系统代理"
        current_name = next((c.name for c in conns if c.uuid == current), None)
        log(f"检测到 {reason} 已开启，开始保护：禁止其他 Wi-Fi 配置自动连接")

        if self.dry_run:
            log("[dry-run] 不修改 NetworkManager")
            self.active = True
            self.snapshot = snapshot
            self.current_uuid = current
            return

        # 先落盘再修改，保证中途崩溃也能恢复
        self.active = True
        self.snapshot = snapshot
        self.current_uuid = current
        save_state(True, snapshot, current)

        failed = 0
        for conn in conns:
            # 当前网络保持原样（留在合盖唤醒后自动恢复），其他网络一律不自动连
            if not conn.autoconnect or conn.uuid == current:
                continue
            try:
                set_autoconnect(conn.uuid, False)
            except Exception as exc:
                failed += 1
                log(f"暂停「{conn.name}」自动连接失败: {exc}")
        if failed:
            log(f"{failed} 个配置修改失败，稍后自动重试")
        else:
            if current_name:
                log(f"当前网络「{current_name}」保持不变；其他网络不会再自动连接，手动切换不受影响")
            else:
                log("当前没有 Wi-Fi 连接；其他网络不会再自动连接，手动切换不受影响")

    # ---- 保护期间复查 ----
    def enforce(self) -> None:
        conns = list_wifi_connections()
        changed = 0
        state_changed = False

        active_now = active_wifi_uuid()
        if active_now and active_now != self.current_uuid:
            # 用户手动换了网络：新网络成为“当前网络”，旧网络不再自动连接
            self.current_uuid = active_now
            current_name = next((c.name for c in conns if c.uuid == active_now), None)
            log(f"当前 Wi-Fi 已变为「{current_name or active_now}」")
            state_changed = True

        for conn in conns:
            if conn.uuid not in self.snapshot:
                # 保护期间新建的已保存网络，关闭代理后恢复为它此刻的值
                self.snapshot[conn.uuid] = conn.autoconnect
                state_changed = True
            desired = self.snapshot[conn.uuid] and (conn.uuid == self.current_uuid)
            if conn.autoconnect == desired:
                continue
            try:
                set_autoconnect(conn.uuid, desired)
                changed += 1
            except Exception as exc:
                log(f"复查时修改「{conn.name}」失败: {exc}")

        if changed or state_changed:
            save_state(True, self.snapshot, self.current_uuid)
        if changed:
            log(f"复查：调整了 {changed} 个 Wi-Fi 配置的自动连接")

    # ---- 恢复 ----
    def deactivate(self, reason: str) -> None:
        log(f"{reason}，恢复 Wi-Fi 自动连接设置")
        if self.dry_run:
            log("[dry-run] 不修改 NetworkManager")
            self.active = False
            self.snapshot = {}
            self.current_uuid = None
            return

        failed = []
        for uuid, wanted in list(self.snapshot.items()):
            try:
                current = get_autoconnect(uuid)
            except Exception as exc:
                failed.append(str(exc))
                continue
            if current is None:
                continue  # 连接已被删除
            if current == wanted:
                continue
            try:
                set_autoconnect(uuid, wanted)
            except Exception as exc:
                failed.append(str(exc))

        if failed:
            # 保留 active 状态，下个轮询继续重试
            log(f"恢复未完成（{len(failed)} 个），稍后重试: {failed[0]}")
            return

        self.active = False
        self.snapshot = {}
        self.current_uuid = None
        self.inactive_ticks = 0
        save_state(False, {})
        log("已恢复原来的 Wi-Fi 自动连接设置")

    # ---- 单次轮询 ----
    def tick(self):
        detection = detect()
        forced = forced_state()
        active_now = forced if forced is not None else (detection["tun"] or detection["proxy"])
        self.ticks += 1

        if self.active:
            if active_now:
                self.inactive_ticks = 0
                if self.ticks % ENFORCE_EVERY == 1:
                    try:
                        self.enforce()
                    except Exception as exc:
                        log(f"复查失败: {exc}")
            else:
                self.inactive_ticks += 1
                if self.inactive_ticks >= DEACTIVATE_TICKS:
                    try:
                        self.deactivate("TUN/系统代理已关闭")
                    except Exception as exc:
                        log(f"恢复失败: {exc}")
        elif active_now:
            try:
                self.activate(detection)
            except Exception as exc:
                log(f"开启保护失败: {exc}")
        return detection

    def shutdown(self) -> None:
        if not self.active:
            return
        try:
            self.deactivate("服务退出")
        except Exception as exc:
            log(f"退出时恢复失败: {exc}")


# --------------------------------------------------------------------------
# 命令
# --------------------------------------------------------------------------

def cmd_status() -> int:
    detection = detect()
    guard_active, snapshot, current = load_state()

    print(f"clash-wifi-guard v{VERSION}")
    print(f"TUN 模式      : {'开' if detection['tun'] else '关'}  ({detection['tun_source']})")
    print(f"系统代理      : {'开' if detection['proxy'] else '关'}  ({detection['proxy_source']})")
    print(f"保护状态      : {'保护中' if guard_active else '未激活'}")
    if snapshot:
        print(f"记录的配置数  : {len(snapshot)}")

    try:
        conns = list_wifi_connections()
        active_uuids = set(
            nmcli("-t", "-f", "UUID", "connection", "show", "--active", check=False)
            .stdout.split()
        )
    except Exception as exc:
        print(f"读取 Wi-Fi 配置失败: {exc}")
        return 1

    if not conns:
        print("Wi-Fi 配置    : 无")
        return 0

    print("Wi-Fi 配置    :")
    for c in conns:
        marks = []
        if c.autoconnect:
            marks.append("自动连接")
        if c.uuid in active_uuids:
            marks.append("当前连接")
        suffix = f"  [{' / '.join(marks)}]" if marks else ""
        print(f"  - {c.name}{suffix}")
    return 0


def cmd_restore() -> int:
    guard_active, snapshot, _current = load_state()
    if not snapshot:
        print("没有需要恢复的记录。")
        if guard_active:
            save_state(False, {})
        return 0

    failed = []
    for uuid, wanted in snapshot.items():
        try:
            current = get_autoconnect(uuid)
        except Exception as exc:
            failed.append(str(exc))
            continue
        if current is None or current == wanted:
            continue
        try:
            set_autoconnect(uuid, wanted)
        except Exception as exc:
            failed.append(str(exc))

    if failed:
        print(f"恢复失败: {failed[0]}")
        return 1

    save_state(False, {})
    print(f"已恢复 {len(snapshot)} 个 Wi-Fi 配置的自动连接设置。")
    return 0


def cmd_once(dry_run: bool) -> int:
    guard = Guard(dry_run=dry_run)
    detection = guard.tick()
    forced = forced_state()
    active_now = forced if forced is not None else (detection["tun"] or detection["proxy"])
    print(f"TUN={detection['tun']} ({detection['tun_source']})  "
          f"代理={detection['proxy']} ({detection['proxy_source']})  "
          f"结论={'保护中' if guard.active else ('应保护' if active_now else '未保护')}")
    return 0


def cmd_run(dry_run: bool) -> int:
    global _stop
    lock = acquire_lock()
    if lock is None:
        log("已有另一个实例在运行，退出。")
        return 1

    guard = Guard(dry_run=dry_run)

    def handle_signal(signum, _frame):
        global _stop
        _stop = True

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    log(f"启动 v{VERSION}（轮询间隔 {POLL_SECONDS:g}s，PID {os.getpid()}）")
    while not _stop:
        try:
            guard.tick()
        except Exception as exc:
            log(f"轮询出错: {exc}")
        slept = 0.0
        while slept < POLL_SECONDS and not _stop:
            time.sleep(0.1)
            slept += 0.1

    guard.shutdown()
    log("已退出")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Clash Verge TUN/系统代理开启时，阻止 NetworkManager 自动切换 Wi-Fi。"
    )
    parser.add_argument(
        "command", nargs="?", default="run",
        choices=["run", "status", "once", "restore"],
        help="run=后台运行（默认）, status=查看状态, once=只检查一次, restore=手动恢复",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印，不修改 NetworkManager")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    args = parser.parse_args(argv)

    if args.command == "status":
        return cmd_status()
    if args.command == "restore":
        lock = acquire_lock()
        if lock is None:
            print("服务正在运行，请先执行：systemctl --user stop clash-wifi-guard")
            return 1
        return cmd_restore()
    if args.command == "once":
        lock = acquire_lock()
        if lock is None:
            print("已有实例在运行。")
            return 1
        return cmd_once(args.dry_run)
    return cmd_run(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
