# scripts/paseo: install kit for the Paseo daemon

Paseo (`@getpaseo/cli`, pinned in `versions.conf` and `app/package-lock.json`) runs Claude Code,
Codex and AGY sessions behind one daemon. This kit installs it on three machines.

```
bash scripts/paseo/mac.sh      plan|install|start|stop|status|uninstall
bash scripts/paseo/contabo.sh  plan|install|start|stop|status|uninstall      # root, via a Run card
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\paseo\winbox.ps1  plan|...|uninstall
```

`plan` changes nothing and lists what would refuse an install. `install` does not start anything.
Every machine takes `install --password-hash '<hash>'` (see Passwords). Contabo also takes
`--phone-ip` (see Port lock).

## What goes where

| | Files | Started by |
|---|---|---|
| Mac | `~/.local/share/mooniex-paseo` | launchd `com.mooniex.paseo`; the plist is in `~/Library/LaunchAgents` from `start` until `stop` |
| Contabo | `/opt/mooniex-paseo` (own Node 22 in `node22/`), `/etc/systemd/system/mooniex-paseo.service` | systemd; `start` enables, `stop` disables |
| winbox | `%LOCALAPPDATA%\mooniex-paseo` | scheduled task `MooniexPaseo`; `start` adds a logon trigger, `stop` removes it |

Config (`config.template.json`): relay off, listens on this machine's Tailscale address only,
password required, `resumeOnStartup` false, no agent-spawning tools injected, no speech models,
no web UI, no API-key provider. The address comes from `tailscale ip -4` and is checked against
`config/hosts.yaml`.

## After a reboot

Paseo comes back by itself on every machine where the last command was `start`. Passwords and
chats survive, because the hash and `home/` are on disk.

- Mac: after the user logs in. launchd loads the plist; the daemon waits up to 5 minutes for the
  Tailscale address and is started again if it fails.
- winbox: about 1 minute after passg logs on (automatic logon is on), because codex and agy read
  their sign-in only in that session. It waits up to 5 minutes for the Tailscale address and tries
  up to 10 times. No admin rights are used.
- Contabo: at boot (systemd). The port lock is loaded again first.

After `stop`, a reboot starts nothing.

## Passwords

One random password per machine (about 99 bits). A machine gets only its bcrypt hash, in
`config.json`. The plain text is kept in Infisical and nowhere else: project `Agents-Core`,
env `prod`, folder `/paseo`, names `PASEO_MAC_PASSWORD`, `PASEO_CONTABO_PASSWORD`,
`PASEO_WINBOX_PASSWORD`.

`contabo.sh make-passwords [mac] [contabo] [winbox]` (default: all three) runs from a Run card on
Contabo. It needs a live keyfetch-writer credential (it lives one day). For each host it makes a
password, stores it, and prints `<host> hash: ...`. No plain text goes to disk, arguments, the
environment or the output. If Infisical cannot be written, nothing is made. An existing password
is replaced only with `--rotate`. The hash is safe to put in a Run card: the password is too long
to guess from it.

Machine identities with access to Agents-Core can read this folder. The CEO copies a password
from the Infisical page on his phone, only when he adds a machine to the app.

To rotate: `make-passwords <host> --rotate`, then on that host `stop`, `install --password-hash`,
`start`.

## Port lock on Contabo

Contabo's daemon runs as root, so only the CEO's phone may reach it. The unit loads its own nft
table `inet mooniex_paseo` before the daemon: port 6767 accepts `lo` and the phone addresses,
and drops everything else (IPv6 too). If the table does not load, Paseo does not start. `stop`
and `uninstall` delete only this table, after the daemon is down. ufw, `f2b-table` and `ts-input`
are not touched.

`--phone-ip` is a phone's Tailscale address (in 100.64/10, not a machine in
`config/hosts.yaml`). Give it once per phone, 1 to 3 times, for example
`--phone-ip <phone-ip-1> --phone-ip <phone-ip-2>`. The addresses are stored only in `/opt/mooniex-paseo/port-lock.nft` (root, 0600) and is
not in this repo or in `status`. To change them: `stop`, `install` with every address again, `start`.

After `start`, check both: from the Mac port 6767 must time out; from each phone it must connect.

## Port lock on winbox

`install` adds one Windows Firewall rule, `MooniexPaseoPortLock`: block TCP 6767 in from every IPv4
address except the CEO's two iPhones. It is a block rule because this machine already allows node.exe
and Tailscale from anywhere, and a block beats every allow. The phone addresses come from Tailscale on
winbox (iOS devices of the same user); not exactly two means nothing is changed. They are kept only in
the rule. `start` reads the rule back and refuses if it is missing or different. `uninstall` removes
it; no other rule is touched. `install` and `uninstall` need an admin token, which ssh to winbox has.
After a phone is replaced: `stop`, `install`, `start`.

After `start`, check both: from the Mac and from Contabo port 6767 must time out; each phone must connect.

## Patched dependencies

`app/package.json` pins these npm overrides: cross-spawn 7.1.2, semver 7.8.6, i18next 26.3.4,
@ai-sdk/provider-utils 3.0.28, qs 6.16.3 (under express). Paseo is 0.22.4 since 24 Dec 2026: 0.22.1
had no Opus 5.6 or Sonnet 5.6 in its model list. `npm audit --omit=dev` shows 6 advisories (was 9),
in markdown-it, linkify-it, parse5 and uuid, pinned exactly by `@getpaseo/server`.
Check them again at each Paseo upgrade.

## Contabo Run card

A pinned Run Inbox script runs alone from a temp folder, without `common.sh`, `kit.mjs` or the
lockfile. So the card unpacks one exact commit (already pulled on Contabo) and runs from there.
The first card makes all three passwords, installs Contabo and prints the Mac and winbox hashes:

```
set -euo pipefail
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
git -C /opt/MoonieXHQ/Agents/Core archive <sha> scripts/paseo config/hosts.yaml config/keyfetch-writer.yaml tools/infisical_setup.py | tar -x -C "$d"
bash "$d/scripts/paseo/contabo.sh" make-passwords --phone-ip <phone-ip-1> --phone-ip <phone-ip-2> | tee "$d/hashes"
h=$(sed -n 's/^contabo hash: //p' "$d/hashes")
bash "$d/scripts/paseo/contabo.sh" install --phone-ip <phone-ip-1> --phone-ip <phone-ip-2> --password-hash "$h"
```

Nothing installed points back into `$d`. `start`, `stop` and `uninstall` use the first three lines
and then `bash "$d/scripts/paseo/contabo.sh" <command>`. If the install line fails, run it again
with the printed `contabo hash`; do not make the passwords again.

From Contabo to winbox over ssh, quote the hash for the Windows shell:
`ssh winbox 'powershell ... winbox.ps1 install -PasswordHash "<hash>"'` (assumes cmd.exe is
the ssh shell; not verified).

## Mac: moving from the test install

Both use port 6767. `install` starts nothing, so it can run while the test daemon is up.

1. `bash scripts/paseo/mac.sh install --password-hash '<mac hash>'`
2. `bash ~/paseo-test/pause.sh` (the phone disconnects).
3. `bash scripts/paseo/mac.sh start`
4. On the phone, remove the old host and add it again: same address and port, new password.
   Chats from the test stay in `~/paseo-test/home`; they are not moved.

Going back: `mac.sh stop`, then start the test daemon again.

## Undo

`uninstall` lists what it would remove; `uninstall --yes` (`-Yes`) does it. It removes only the
paths in `manifest.json` (chats in `home/` included; `--keep-home` keeps them). It also removes
Codex `[projects."…"] trust_level` entries that are both new since install and for a folder
opened in Paseo; the previous `config.toml` is kept as `config.toml.paseo-kit.bak`. Infisical entries stay.

If an install stops part way, it prints the two commands: run `install` again, or `uninstall`.

## Not covered

- Tailscale ACL, firewall rules, phone app setup, provider logins, agy on Contabo.
- winbox: no memory limit on the daemon.
- Claude transcripts under `~/.claude/projects` and Codex sessions written by agents stay.
- Org tooling inside Paseo: design note in `ORG-ADAPTER.md`.
- Upgrades: change `versions.conf`, `app/package.json`, the lockfile, then `install` again.
