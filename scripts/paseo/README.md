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

Random per machine (about 99 bits). Only its bcrypt hash is in `config.json`; the plain text is
never printed.

- Mac, `--sink keychain` (default). Copy it, then paste on the phone (Universal Clipboard):
  `security find-generic-password -a mooniex-paseo -s mooniex-paseo -w | tr -d '\n' | pbcopy`
- Contabo and winbox, `--sink hash` (default): the plain text never exists on those machines.
  1. On the Mac, after `mac.sh install`: `bash scripts/paseo/mac.sh make-password contabo` (or
     `winbox`). It keeps the password in the Mac Keychain as `mooniex-paseo-<host>` and prints
     the hash and the copy command. An existing entry needs `--rotate-password`.
  2. On the machine: `install --password-hash '<hash>'` (`-PasswordHash` on winbox). The password
     is too long to guess from its hash, so the hash may appear in a Run card command.

  **This needs CTO/CEO agreement:** keeping these passwords in the Keychain, not Infisical,
  departs from the rule that every secret lives in Infisical. macOS also lets any process of the
  same user read an entry made with `security` without a prompt, so every agent session on the Mac
  can read these passwords, and the Contabo one opens a root daemon.
- Alternative, `--sink infisical`: the machine makes the password and writes
  `PASEO_<HOST>_PASSWORD` into the project named by `PASEO_INFISICAL_PROJECT`, through
  `tools/infisical_setup.py put` (needs a valid keyfetch-writer credential there, and the project
  in `config/keyfetch-writer.yaml`). Which project is not decided.

To rotate: stop the daemon, then install with a new hash (or `--rotate-password`).

## Contabo Run card

A pinned Run Inbox script runs alone from a temp folder, without `common.sh`, `kit.mjs` or the
lockfile. So the card unpacks one exact commit (already pulled on Contabo) and runs from there:

```
set -euo pipefail
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
git -C /opt/MoonieXHQ/Agents/Core archive <sha> scripts/paseo config/hosts.yaml tools/infisical_setup.py | tar -x -C "$d"
bash "$d/scripts/paseo/contabo.sh" install --password-hash '<hash>'
```

Nothing installed points back into `$d`. `start`, `stop` and `uninstall` use the same lines with
that command instead. With `--sink infisical`, add `config/keyfetch-writer.yaml` to the archive.

From Contabo to winbox over ssh, quote the hash for the Windows shell:
`ssh winbox 'powershell ... winbox.ps1 install -PasswordHash "<hash>"'` (assumes cmd.exe is
the ssh shell; not verified).

## Mac: moving from the test install

Both use port 6767. `install` starts nothing, so it can run while the test daemon is up.

1. `bash scripts/paseo/mac.sh install`
2. `bash ~/paseo-test/pause.sh` (the phone disconnects).
3. `bash scripts/paseo/mac.sh start`
4. On the phone, remove the old host and add it again: same address and port, new password.
   Chats from the test stay in `~/paseo-test/home`; they are not moved.

Going back: `mac.sh stop`, then start the test daemon again.

## Undo

`uninstall` lists what it would remove; `uninstall --yes` (`-Yes`) does it. It removes only the
paths in `manifest.json` (chats in `home/` included; `--keep-home` keeps them). It also removes
Codex `[projects."…"] trust_level` entries that are both new since install and for a folder
opened in Paseo; the previous `config.toml` is kept as `config.toml.paseo-kit.bak`. On the Mac
it also deletes the Keychain entries the kit made, including those from `make-password` (not with
`--keep-home`). Infisical entries stay.

If an install stops part way, it prints the two commands: run `install` again, or `uninstall`.

## Not covered

- Tailscale ACL, firewall rules, phone app setup, provider logins, agy on Contabo.
- winbox: no memory limit on the daemon; no Windows Firewall rule is created (adding one needs admin).
- Claude transcripts under `~/.claude/projects` and Codex sessions written by agents stay.
- Org tooling inside Paseo: design note in `ORG-ADAPTER.md`.
- Upgrades: change `versions.conf`, `app/package.json`, the lockfile, then `install` again.
