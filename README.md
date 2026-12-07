# linux-clash-wifi-guard

> 当 **Clash Verge** 的 **TUN 模式** 或 **系统代理** 开启时，阻止 Ubuntu 的
> NetworkManager 自动切换到其他已保存的 Wi-Fi 网络；关闭代理后自动恢复原设置。

仓库名：`linux-clash-wifi-guard`  
安装后的程序与服务名：`clash-wifi-guard`

---

## 这个项目解决什么问题

这个项目主要面向**大学生和经常使用代理的 Linux 用户**。

典型场景：

- 在宿舍、教室、图书馆、食堂之间移动，经常用 Clash Verge 的 TUN 或系统代理上网；
- 系统里保存了校园网、手机热点、室友热点等多个 Wi-Fi；
- 偶尔外出时忘记关闭代理，Ubuntu 的 NetworkManager 可能自动连接到一个
  “已保存但不适合走代理”的网络；
- 这会导致代理流量走错出口、网络环境突变，甚至在不可信网络下产生不必要的暴露风险。

`linux-clash-wifi-guard` 在代理开启期间，只保留**当前 Wi-Fi** 的自动重连能力，
禁止其他已保存 Wi-Fi 自动连接。这样系统不会“自己换网”，但当前连接不会断开，
你手动切换网络也完全自由。代理关闭后，自动恢复原来的设置。

目标是降低“代理开启时系统自动换到未预期网络”的风险，保护个人上网安全。

> 它不是防火墙，也不能替代代理软件自身的安全配置。它只解决
> “NetworkManager 在代理开启时自动切换 Wi-Fi”这一件事。

## 它具体做什么

| 场景 | 行为 |
| --- | --- |
| TUN / 系统代理开启 | 把**除当前网络外**所有已保存 Wi-Fi 配置的 `autoconnect` 改成 `no` |
| 当前正在用的 Wi-Fi | **保持连接和自动重连能力**（合盖唤醒后还能自己回来） |
| 你手动点另一个 Wi-Fi | **不干预**，可以正常连接，并自动成为新的“当前网络” |
| 当前 Wi-Fi 掉线 | 只会重试同一个网络，不会自动连到其他已保存网络 |
| TUN / 系统代理关闭 | 把 `autoconnect` 恢复成开启保护前的原值 |
| 程序退出 / 重启 / 崩溃 | 状态落盘，下次启动会接着处理或恢复 |

> 没有选择“直接关掉 Wi-Fi 无线电”，是因为那会在 TUN 期间把底层网络一起断掉，
> 代理也会彻底没网。这里的做法达到同样目的：**不再自动换网**，但保留当前链路；
> 手动换网仍然自由。

## 工作原理

1. **检测 TUN**
   - 优先读取 Clash Verge 的 mihomo 管理接口
     `/run/clash-verge-service/users/<uid>/verge-mihomo.sock`，
     读取 `/configs` 里的 `tun.enable`；
   - 用 `/sys/class/net/*/tun_flags` 作为兜底；
   - 再参考 `verge.yaml` 的 `enable_tun_mode`。

2. **检测系统代理**
   - 读取 GNOME 的 `org.gnome.system.proxy mode`
     （`manual` / `auto` 视为开启）；
   - 读不到时退回 `verge.yaml` 的 `enable_system_proxy`。

3. **阻止自动切换**
   - NetworkManager 只会自动激活 `autoconnect=yes` 的配置；
   - 只保留“当前网络”一个可自动连接，其他全部设为 `no`；
   - 当前连接不受影响，掉线/漫游时不会再自动连到别的已保存网络；
   - 同时当前网络在合盖唤醒后仍能自己恢复。

4. **轮询与恢复**
   - 每 2 秒轮询一次；
   - 关闭代理后约 4 秒恢复；
   - 保护期间每 10 秒复查一次，防止新保存的网络又打开自动连接。

## 适用环境

| 项目 | 要求 |
| --- | --- |
| 系统 | Linux（Ubuntu 24.04 已验证） |
| 网络管理 | NetworkManager + `nmcli` |
| 服务管理 | systemd user service |
| 桌面 | GNOME（系统代理检测使用 `gsettings`） |
| 代理软件 | Clash Verge Rev（mihomo 内核） |
| Python | 3.8+ |

当前主要验证：

- Ubuntu 24.04 + GNOME
- NetworkManager
- Clash Verge Rev（service 模式）

其他使用 NetworkManager + systemd 的发行版大概率也能用，但尚未逐一验证。

后续会积极适配更多桌面环境、发行版和 Clash Verge 安装形式（如 KDE、Flatpak），
并补充自动化测试。

## 安装

需要先安装并至少运行过一次 Clash Verge Rev。

```bash
git clone git@github.com:<your-github-name>/linux-clash-wifi-guard.git
cd linux-clash-wifi-guard
bash install.sh
```

如果使用 HTTPS：

```bash
git clone https://github.com/<your-github-name>/linux-clash-wifi-guard.git
```

安装后会立即启动，并设置为登录自启（`systemctl --user`）。

Ubuntu 默认允许当前桌面用户修改 NetworkManager 连接，因此不需要 root。
如果你的发行版 polkit 策略要求授权，程序会无法修改连接，详见“已知限制”。

## 查看状态

```bash
python3 ~/.local/share/clash-wifi-guard/clash_wifi_guard.py status
```

输出示例：

```text
TUN 模式      : 关  (-)
系统代理      : 关  (gsettings=none)
保护状态      : 未激活
Wi-Fi 配置    :
  - Campus-Wi-Fi  [自动连接 / 当前连接]
  - Phone-Hotspot [自动连接]
```

代理开启后，除当前网络外的 Wi-Fi 配置不再显示“自动连接”。

## 测试

1. 打开 Clash Verge 的 TUN 或系统代理。
2. 执行 `status`，应看到「保护中」，且**除当前网络外**其他 Wi-Fi 配置不再
   显示「自动连接」。
3. 关闭 TUN / 系统代理，约 4 秒后再看，应恢复「未激活」，`autoconnect` 回到原值。
4. 查看日志：

```bash
journalctl --user -u clash-wifi-guard -f
```

不想等真实开关，也可以模拟：

```bash
# 模拟“代理开启”，只跑一次；会真的修改 autoconnect
WIFI_GUARD_FORCE=1 python3 ~/.local/share/clash-wifi-guard/clash_wifi_guard.py once

# 恢复
python3 ~/.local/share/clash-wifi-guard/clash_wifi_guard.py restore
```

## 常用命令

```bash
systemctl --user status clash-wifi-guard      # 服务状态
systemctl --user restart clash-wifi-guard     # 重启
journalctl --user -u clash-wifi-guard -f      # 实时日志

python3 ~/.local/share/clash-wifi-guard/clash_wifi_guard.py status   # 查看状态
python3 ~/.local/share/clash-wifi-guard/clash_wifi_guard.py restore  # 手动恢复
```

## 卸载

```bash
bash uninstall.sh
```

卸载前会先停止服务，并尝试恢复原来的 `autoconnect` 设置。

## 已知限制

- 只支持 Linux，不支持 Windows / macOS。
- 只处理 **Wi-Fi**；有线连接（Ethernet）不受影响，插网线仍然优先。
- 不处理同一个 SSID 下不同 AP 之间的正常漫游（那是 802.11 层行为，不是换网络）。
- 目前系统代理检测依赖 GNOME `gsettings`；KDE 等桌面尚未适配。
- 目前未覆盖 Flatpak 沙盒版 Clash Verge 的配置目录。
- 部分发行版的 polkit 策略可能要求授权，导致 user service 无法修改连接。
- 它不是防火墙；不经过系统代理的应用仍可能直接访问网络。
- 保护期间如果你手动把某个**非当前**网络的“自动连接”重新打开，程序会在
  10 秒内再次关闭它；代理关闭后恢复原值。

## Roadmap

- 适配 KDE 的系统代理检测（`kreadconfig5/6`）
- 适配 Flatpak 版 Clash Verge 的配置路径
- 增加更多发行版/桌面环境的验证
- 补充单元测试和 GitHub Actions
- 可选的更严格模式（例如连当前网络也不保留自动重连）

## 隐私

- 无遥测、无外部网络请求；
- 只读取本机 Clash Verge / mihomo 的配置和本地 unix socket；
- 状态文件保存在 `~/.local/state/clash-wifi-guard/state.json`；
- 不收集任何个人信息。

## 免责声明

本项目会修改 NetworkManager 的 Wi-Fi 自动连接设置。虽然程序会在代理关闭、
服务退出或卸载时尝试恢复，但仍建议你先了解其行为再使用。

本项目按 MIT 许可证“按原样”提供，不提供任何担保，也不对因使用本项目造成的
网络中断、配置异常或数据损失负责。本项目与 Clash Verge 官方无隶属关系。

## License

[MIT](LICENSE)

---

## English (summary)

`linux-clash-wifi-guard` is a small Linux daemon for Ubuntu / NetworkManager.
While Clash Verge's TUN mode or system proxy is enabled, it prevents
NetworkManager from auto-connecting to other saved Wi-Fi networks. The
currently connected network is kept (and may reconnect after suspend), manual
switching is never blocked, and the original `autoconnect` settings are
restored when the proxy is turned off.

**Why:** it was built for students and Linux users who use a proxy while moving
between hotspots and campus Wi-Fi. Forgetting to disable the proxy when going
out can make Ubuntu auto-connect to another saved network, which may not be
suitable for proxied traffic. This tool reduces that risk. It is not a firewall
and does not replace the proxy's own security settings.

**Supported:** Ubuntu 24.04 + GNOME + NetworkManager + systemd + Clash Verge Rev
(mihomo). Other NetworkManager + systemd distributions are likely to work but
have not all been verified. KDE, Flatpak and more distributions are planned.

**Install:**

```bash
git clone https://github.com/<your-github-name>/linux-clash-wifi-guard.git
cd linux-clash-wifi-guard
bash install.sh
```

**Status:**

```bash
python3 ~/.local/share/clash-wifi-guard/clash_wifi_guard.py status
```

**How it works:** it reads the mihomo `/configs` API and GNOME proxy settings to
detect whether the proxy is active, then sets `autoconnect=no` on every saved
Wi-Fi profile except the currently active one. When the proxy is off, the
original settings are restored.

**Limitations:** Linux only; Wi-Fi only; GNOME-only proxy detection for now;
polkit policies may require additional authorization on some distributions.
See the Chinese section above for details.
