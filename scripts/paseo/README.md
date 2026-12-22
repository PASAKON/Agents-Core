# scripts/paseo: install kit for the Paseo daemon

Paseo (`@getpaseo/cli`, pinned in `versions.conf` and `app/package-lock.json`) runs Claude Code,
Codex and AGY sessions behind one daemon. This kit installs it on three machines.

```
bash scripts/paseo/mac.sh      plan|install|start|stop|status|uninstall
bash scripts/paseo/contabo.sh  plan|install|start|stop|status|uninstall      # root, via a Run card
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\paseo\winbox.ps1  plan|...|uninstall
```

`plan` changes nothing and lists what would refuse an install. `install` does not start anything.

## What goes where

| | Files | Started by |
|---|---|---|
| Mac | `~/.local/share/mooniex-paseo` | launchd `com.mooniex.paseo`; the plist is in `~/Library/LaunchAgents` only between `start` and `stop` |
| Contabo | `/opt/mooniex-paseo` (own Node 22 in `node22/`), `/etc/systemd/system/mooniex-paseo.service` | systemd; `start` enables, `stop` disables |
| winbox | `%LOCALAPPDATA%\mooniex-paseo` | scheduled task `MooniexPaseo`, no trigger: only `start` runs it |

Config (`config.template.json`): relay off, listens on this machine's Tailscale address only,
password required, `resumeOnStartup` false, no agent-spawning tools injected, no speech models,
no web UI, no API-key provider. The address comes from `tailscale ip -4` and is checked against
`config/hosts.yaml`.

winbox has no autostart on purpose: it runs a live EA. After a reboot, run `start` while passg
is logged on (codex and agy read their sign-in only in that session).

## Password

Random per machine, made on that machine. Only its bcrypt hash is in `config.json`. The plain
text goes to one store through stdin and is never printed.

- Mac, default `--sink keychain`. Copy it, then paste on the phone (Universal Clipboard):
  `security find-generic-password -a mooniex-paseo -s mooniex-paseo -w | tr -d '\n' | pbcopy`
- Contabo and winbox, `--sink infisical`: writes `PASEO_<HOST>_PASSWORD` into the project named
  by `PASEO_INFISICAL_PROJECT`, through `tools/infisical_setup.py put` (needs a valid
  keyfetch-writer credential on that machine; the project must be in `config/keyfetch-writer.yaml`).
  The CEO reads it in the Infisical web page. **Which project is not decided**: until it is,
  `install` refuses on these two machines.

`--rotate-password` replaces it (stop the daemon first).

## Mac: moving from the test install

Both use port 6767, so `install` refuses while the test daemon runs.

1. `bash ~/paseo-test/pause.sh` (the phone disconnects).
2. `bash scripts/paseo/mac.sh install && bash scripts/paseo/mac.sh start`
3. On the phone, remove the old host and add it again: same address and port, new password.
   Chats from the test stay in `~/paseo-test/home`; they are not moved.

Going back: `mac.sh stop`, then start the test daemon again.

## Undo

`uninstall` lists what it would remove; `uninstall --yes` (`-Yes`) does it. It removes only the
paths in `manifest.json` (chats in `home/` included; `--keep-home` keeps them). It also removes
Codex `[projects."…"] trust_level` entries that are both new since install and for a folder
opened in Paseo; the previous `config.toml` is kept as `config.toml.paseo-kit.bak`. The
Infisical entry stays.

If an install stops part way, it prints the two commands: run `install` again, or `uninstall`.

## Not covered

- Tailscale ACL, firewall rules, phone app setup, provider logins, agy on Contabo.
- winbox: no memory limit on the daemon; no Windows Firewall rule is created (adding one needs admin).
- Claude transcripts under `~/.claude/projects` and Codex sessions written by agents stay.
- Org tooling inside Paseo: design note in `ORG-ADAPTER.md`.
- Upgrades: change `versions.conf`, `app/package.json`, the lockfile, then `install` again.
