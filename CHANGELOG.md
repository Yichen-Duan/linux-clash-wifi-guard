# Changelog

## [1.0.0] - 2026-12-07

### Added

- Initial release.
- Detect Clash Verge TUN mode via the mihomo `/configs` API, with
  `/sys/class/net/*/tun_flags` and `verge.yaml` fallbacks.
- Detect GNOME system proxy via `gsettings`, with `verge.yaml` fallback.
- Keep the currently active Wi-Fi profile auto-connectable and set
  `autoconnect=no` on the other saved Wi-Fi profiles while the proxy is on.
- Restore the original `autoconnect` settings when the proxy is turned off,
  the service exits, or the machine restarts.
- Persist state so a crash or restart does not lose the original settings.
- Provide `install.sh`, `uninstall.sh`, a systemd user unit, and a `status`
  command.
