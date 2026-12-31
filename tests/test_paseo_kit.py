"""scripts/paseo: the Paseo install kit (mac.sh, contabo.sh, winbox.ps1, kit.mjs).

Everything runs on a copy of the kit inside tmp_path, with fake tailscale / df / npm /
launchctl / systemctl / nft on PATH and a temporary HOME. Nothing on this machine
is installed or started. winbox.ps1 is only read as text: there is no PowerShell here.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "scripts" / "paseo"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")

MAC_IP = "100.64.0.11"
VPS_IP = "100.64.0.22"
HASH = "$2b$12$" + "Ab1./" * 10 + "xyz"
PHONE_IP = "100.64.0.33"
PHONE2_IP = "100.64.0.44"
VPS = ("--password-hash", HASH, "--phone-ip", PHONE_IP)
PASSWORD = r"(\w{5}-){3}\w{5}"

FAKE_NPM = r"""#!/bin/sh
# stands in for `npm ci`: the few files the kit touches afterwards
echo "npm $*" >> "$HOME/npm.log"
while [ $# -gt 0 ]; do [ "$1" = --cache ] && mkdir -p "$2" && echo x > "$2/blob"; shift; done
n=node_modules
mkdir -p $n/@getpaseo/server/dist/server/server/agent/idle-runtime-cleanup $n/@getpaseo/cli/bin $n/node-pty/scripts $n/esbuild
printf '{"type":"module","exports":{"./auth":"./auth.js"}}' > $n/@getpaseo/server/package.json
printf 'import {createHash} from "node:crypto";\nexport const hashDaemonPassword = (p) => "$2b$12$" + createHash("sha256").update(p).digest("hex").slice(0, 53);\n' > $n/@getpaseo/server/auth.js
if [ -n "${FAKE_IDLE_INDEX_SRC:-}" ]; then cp "$FAKE_IDLE_INDEX_SRC" $n/@getpaseo/server/dist/server/server/agent/idle-runtime-cleanup/index.js; fi
: > $n/@getpaseo/cli/bin/paseo
: > $n/node-pty/scripts/prebuild.js
: > $n/node-pty/scripts/post-install.js
: > $n/esbuild/install.js
printf 'exports.spawn = () => ({ onExit: (f) => f({ exitCode: 0 }) });\n' > $n/node-pty/index.js
"""


FAKE_INFISICAL = r'''
import os, sys
vault, args = VAULT, sys.argv[1:]
open(os.path.join(vault, "calls"), "a").write(" ".join(args) + "\n")
fail = lambda what: os.path.exists(os.path.join(vault, "fail-" + what))
if args[0] == "mkdir":
    sys.exit("writer credential expired" if fail("mkdir") else 0)
name = args[3]
if args[0] == "last4":
    if fail("last4"):
        sys.exit("Infisical API error: HTTP 500")
    if not os.path.exists(os.path.join(vault, name)):
        sys.exit("Agents-Core/prod/paseo has no secret " + name)
    print("last4=zzzz")
else:
    value = sys.stdin.read()
    if fail(name):
        sys.exit("store refused " + value.strip())
    open(os.path.join(vault, name), "w").write(value)
    print("created " + name + " last4=" + value.strip()[-4:])
'''


FAKE_IDLE_JS = (
    'import { withTimeout } from "../../../utils/promise-timeout.js";\n'
    'const IDLE_PERIOD_MS = 60 * 60000;\n'
    'export function createIdleRuntimeCleanup(options) {\n'
    '    const isProtected = options.isProtected ?? (() => false);\n'
    '    const now = options.now ?? Date.now;\n'
    '    function baselineAllows(family) {\n'
    '        return family.every((runtime) => runtime.isEligible() && !isProtected(runtime.agentId));\n'
    '    }\n'
    '    async function collect() {\n'
    '        const runtimes = options.runtimes();\n'
    '        const blocks = new Map();\n'
    '        for (const runtime of runtimes) {\n'
    '            const family = [runtime];\n'
    '            try {\n'
    '                const { veto, failure } = baselineAllows(family)\n'
    '                    ? { veto: false, failure: undefined }\n'
    '                    : { veto: true, failure: undefined };\n'
    '                if (veto || failure) continue;\n'
    '                const timestamp = now();\n'
    '                const idleSince = runtime.lastActivityAt;\n'
    '                if (timestamp - idleSince < IDLE_PERIOD_MS)\n'
    '                    continue;\n'
    '                const revalidate = () => (\n'
    '                        baselineAllows(family));\n'
    '                await runtime.closeIfEligible(revalidate);\n'
    '            } catch {}\n'
    '        }\n'
    '    }\n'
    '    return { collect, withTimeout };\n'
    '}\n'
)


class Sandbox:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.repo = tmp / "repo"
        shutil.copytree(KIT, self.repo / "scripts" / "paseo")
        self.fake_idle_js = tmp / "fake-idle-index.js"
        self.fake_idle_js.write_text(FAKE_IDLE_JS, encoding="utf-8")
        stock_sha = hashlib.sha256(self.fake_idle_js.read_bytes()).hexdigest()
        vconf = self.repo / "scripts" / "paseo" / "versions.conf"
        vtext = re.sub(r"^IDLE_CLEANUP_SHA256_STOCK=.*$", f"IDLE_CLEANUP_SHA256_STOCK={stock_sha}", vconf.read_text(encoding="utf-8"), flags=re.M)
        vtext = re.sub(r"^IDLE_CLEANUP_SHA256_PATCHED=.*$", "IDLE_CLEANUP_SHA256_PATCHED=", vtext, flags=re.M)
        vconf.write_text(vtext, encoding="utf-8")
        if NODE:
            patched_sha = subprocess.run(
                [NODE, str(self.repo / "scripts" / "paseo" / "apply-idle-patch.mjs"), str(self.fake_idle_js), "--versions", str(vconf), "--print-patched-sha"],
                capture_output=True, text=True, check=True, timeout=15,
            ).stdout.strip()
            vconf.write_text(
                re.sub(r"^IDLE_CLEANUP_SHA256_PATCHED=.*$", f"IDLE_CLEANUP_SHA256_PATCHED={patched_sha}", vtext, flags=re.M),
                encoding="utf-8",
            )
        (self.repo / "config").mkdir()
        (self.repo / "config" / "hosts.yaml").write_text(
            f"hosts:\n  mac:\n    mesh_ssh: u@{MAC_IP}\n  contabo:\n    mesh_ssh: root@{VPS_IP}\n"
        )
        (self.repo / "tools").mkdir()
        self.vault = tmp / "vault"
        self.vault.mkdir()
        (self.repo / "config" / "keyfetch-writer.yaml").write_text("projects: [Agents-Core]\n")
        (self.repo / "tools" / "infisical_setup.py").write_text(FAKE_INFISICAL.replace("VAULT", repr(str(self.vault))))
        self.home = tmp / "home"
        self.home.mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.log = tmp / "calls.log"
        self.meminfo = tmp / "meminfo"
        self.meminfo.write_text("MemTotal: 8000000 kB\nMemAvailable: 4200000 kB\n")
        self.units = tmp / "units"
        self.units.mkdir()
        self.base = tmp / "base"
        self.env = {
            "PATH": f"{self.bin}:{Path(NODE or '/usr/bin/node').parent}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.home),
            "PASEO_KIT_BASE": str(self.base),
            "PASEO_KIT_SYSTEMD_DIR": str(self.units),
            "PASEO_KIT_MEMINFO": str(self.meminfo),
            "FAKE_IDLE_INDEX_SRC": str(self.fake_idle_js),
        }
        self.fake("tailscale", f"echo {MAC_IP}")
        self.df(used=50, free_gb=40)
        self.fake("npm", FAKE_NPM, raw=True)
        self.fake("uname", '[ "$1" = -m ] && echo x86_64 || echo Darwin')
        self.fake("sysctl", "echo 8589934592")
        self.fake("lsof", "exit 1")
        self.fake("launchctl", f'echo "launchctl $*" >> {self.log}; [ "$1" = print ] && exit 1; exit 0')

    def fake(self, name: str, body: str, raw: bool = False) -> None:
        path = self.bin / name
        path.write_text(body if raw else f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def df(self, used: int, free_gb: int) -> None:
        kb = free_gb * 1048576
        self.fake("df", f"echo header; echo '/dev/x 999999999 1 {kb} {used}% /'")

    def stored(self, host: str) -> str:
        return (self.vault / f"PASEO_{host.upper()}_PASSWORD").read_text().strip()

    def as_contabo(self) -> None:
        self.fake("tailscale", f"echo {VPS_IP}")
        self.fake("uname", '[ "$1" = -m ] && echo x86_64 || echo Linux')
        self.fake("id", "echo 0")
        self.fake("ss", "exit 0")
        self.fake("tmux", "exit 0")
        loaded = self.tmp / "nft-loaded"
        self.fake("nft", f'''echo "nft $*" >> {self.log}
case "$1" in
  list) [ -f {loaded} ] ;;
  delete) rm -f {loaded} ;;
esac''')
        self.fake("systemctl", f'echo "systemctl $*" >> {self.log}; [ "$1" = is-active ] && exit 1; exit 0')

    def fake_node_download(self, pin_matches: bool = True) -> None:
        """A tarball whose node/npm are the local node and the fake npm."""
        conf = self.repo / "scripts" / "paseo" / "versions.conf"
        version = re.search(r"^NODE_VERSION=(.*)$", conf.read_text(), re.M).group(1)
        tar_path = self.tmp / "node.tar.xz"
        with tarfile.open(tar_path, "w:xz") as tar:
            for name, body in (
                ("node", f'#!/bin/sh\n[ "$1" = -v ] && {{ echo v{version}; exit 0; }}\nexec {NODE} "$@"\n'),
                ("npm", FAKE_NPM),
            ):
                data = body.encode()
                info = tarfile.TarInfo(f"node-v{version}-linux-x64/bin/{name}")
                info.size, info.mode = len(data), 0o755
                tar.addfile(info, io.BytesIO(data))
        if pin_matches:
            digest = hashlib.sha256(tar_path.read_bytes()).hexdigest()
            conf.write_text(re.sub(r"NODE_SHA256_LINUX_X64=.*", f"NODE_SHA256_LINUX_X64={digest}", conf.read_text()))
        self.fake("curl", f'while [ "$1" != -o ]; do shift; done; cp {tar_path} "$2"')

    def run(self, script: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.repo / "scripts" / "paseo" / script), *args],
            env=self.env, capture_output=True, text=True, timeout=60,
        )

    def snapshot(self) -> dict[str, bytes]:
        return {
            str(p.relative_to(self.tmp)): p.read_bytes() if p.is_file() else b""
            for p in self.tmp.rglob("*")
        }


@pytest.fixture
def box(tmp_path):
    return Sandbox(tmp_path)


def kit(*args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, str(KIT / "kit.mjs"), *args], capture_output=True, text=True, timeout=30, **kwargs)


# ---- pins and config --------------------------------------------------------

def test_versions_match_lockfile_and_nothing_floats():
    pins = dict(
        line.split("=", 1) for line in (KIT / "versions.conf").read_text().splitlines()
        if line and not line.startswith("#")
    )
    package = json.loads((KIT / "app" / "package.json").read_text())
    lock = json.loads((KIT / "app" / "package-lock.json").read_text())
    assert package["dependencies"] == {"@getpaseo/cli": pins["PASEO_VERSION"]}
    for name in ("cli", "server"):
        assert lock["packages"][f"node_modules/@getpaseo/{name}"]["version"] == pins["PASEO_VERSION"]
    assert re.fullmatch(r"[0-9a-f]{64}", pins["NODE_SHA256_LINUX_X64"])
    assert all(v.get("integrity") for k, v in lock["packages"].items() if k)


def test_every_install_script_in_the_lock_is_handled():
    lock = json.loads((KIT / "app" / "package-lock.json").read_text())
    with_scripts = {k.split("node_modules/")[-1] for k, v in lock["packages"].items() if v.get("hasInstallScript")}
    # --ignore-scripts turns them off; a new one must be looked at, not silently skipped
    assert with_scripts == {"esbuild", "msgpackr-extract", "node-pty"}


@needs_node
def test_rendered_config_and_password_rules(tmp_path):
    out = tmp_path / "home" / "config.json"
    template = str(KIT / "config.template.json")
    assert kit("render", template, MAC_IP, "6767", str(out)).returncode == 0
    config = json.loads(out.read_text())
    assert config["daemon"]["listen"] == f"{MAC_IP}:6767"
    assert config["daemon"]["relay"] == {"enabled": False}
    assert config["agents"] == {"resumeOnStartup": False}
    assert "0.0.0.0" not in out.read_text()
    assert out.stat().st_mode & 0o077 == 0
    refused = kit("check-config", str(out))
    assert refused.returncode == 1 and "password" in refused.stderr

    # a hash and settings made later survive a re-render
    config["daemon"]["auth"] = {"password": "$2b$12$abc"}
    config["daemon"]["usage"] = {"enabled": True}
    out.write_text(json.dumps(config))
    assert kit("render", template, MAC_IP, "6767", str(out)).returncode == 0
    assert kit("check-config", str(out)).returncode == 0
    assert json.loads(out.read_text())["daemon"]["usage"] == {"enabled": True}

    for ip in ("0.0.0.0", "127.0.0.1", "192.168.1.5"):
        assert kit("render", template, ip, "6767", str(out)).returncode == 1


@needs_node
@pytest.mark.parametrize(
    "change",
    [
        {"daemon": {"listen": "0.0.0.0:6767"}},
        {"daemon": {"relay": {"enabled": True}}},
        {"agents": {"resumeOnStartup": True}},
        {"agents": {"providers": {"x": {"env": {"GEMINI_API_KEY": "v"}}}}},
    ],
)
def test_check_config_refuses_unsafe(tmp_path, change):
    config = {
        "daemon": {"listen": f"{MAC_IP}:6767", "relay": {"enabled": False}, "auth": {"password": "$2b$12$x"}},
        "agents": {"resumeOnStartup": False},
    }
    for section, values in change.items():
        config[section].update(values)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    assert kit("check-config", str(path)).returncode == 1


def test_template_and_kit_hold_no_secret():
    text = "".join(p.read_text() for p in KIT.iterdir() if p.is_file())
    assert not re.search(r"\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}", text)
    assert not re.search(r"100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+", text), "read IPs from hosts.yaml"
    assert not re.search(r"[\w.+-]+@gmail\.com", text)


# ---- plan and refusals ------------------------------------------------------

@needs_node
@pytest.mark.parametrize("script", ["mac.sh", "contabo.sh"])
def test_plan_changes_nothing(box, script):
    if script == "contabo.sh":
        box.as_contabo()
    before = box.snapshot()
    result = box.run(script, "plan")
    assert result.returncode == 0, result.stderr
    assert "install would REFUSE" in result.stdout
    result = box.run(script, "plan", *(VPS if script == "contabo.sh" else ("--password-hash", HASH)))
    assert PHONE_IP not in result.stdout
    assert "Nothing is changed" in result.stdout and "preflight: OK" in result.stdout
    assert '"relay": { "enabled": false }' in result.stdout and "0.0.0.0" not in result.stdout
    assert box.snapshot() == before


def _refused(box, script: str, expect: str) -> None:
    before = box.snapshot()
    result = box.run(script, "install")
    assert result.returncode == 1, result.stdout
    assert "REFUSED" in result.stderr and expect in result.stderr, result.stderr
    assert box.snapshot() == before and not box.base.exists()


@needs_node
def test_mac_refusals(box):
    box.df(used=50, free_gb=4)
    _refused(box, "mac.sh", "disk: 4 GB free")
    box.df(used=50, free_gb=40)
    box.fake("tailscale", "exit 1")
    _refused(box, "mac.sh", "tailscale: no 100.x")
    box.fake("tailscale", f"echo {VPS_IP}")
    _refused(box, "mac.sh", "config/hosts.yaml says mac")
    box.fake("tailscale", f"echo {MAC_IP}")
    box.fake("node", "echo v20.20.2")
    _refused(box, "mac.sh", "Paseo needs >= 22.16.0")
    (box.bin / "node").unlink()
    box.fake("sysctl", "echo 4294967296")
    _refused(box, "mac.sh", "ram:")


@needs_node
def test_contabo_refusals(box):
    box.as_contabo()
    box.df(used=90, free_gb=40)
    _refused(box, "contabo.sh", "disk: 90% used")
    box.df(used=50, free_gb=40)
    box.meminfo.write_text("MemTotal: 8000000 kB\nMemAvailable: 700000 kB\n")
    _refused(box, "contabo.sh", "ram: 91% used")
    box.meminfo.write_text("MemTotal: 8000000 kB\nMemAvailable: 4200000 kB\n")
    _refused(box, "contabo.sh", "contabo.sh make-passwords contabo")
    _refused(box, "contabo.sh", "--phone-ip <the CEO's phone Tailscale address> is required")
    before = box.snapshot()
    for bad in ("secret", HASH[:-1], HASH + "x", HASH.replace("$12$", "$04$"), f"'{HASH}'"):
        result = box.run("contabo.sh", "install", "--password-hash", bad, "--phone-ip", PHONE_IP)
        assert result.returncode == 1 and "not a bcrypt" in result.stderr, bad
    for bad, why in (
        ("192.168.1.5", "not a Tailscale IPv4"), ("100.63.0.1", "not a Tailscale IPv4"),
        ("100.128.0.1", "not a Tailscale IPv4"), ("100.64.0.999", "not a Tailscale IPv4"),
        (f"{PHONE_IP} accept", "not a Tailscale IPv4"), (f"{PHONE_IP}/10", "not a Tailscale IPv4"),
        (MAC_IP, "a machine in config/hosts.yaml"), (VPS_IP, "a machine in config/hosts.yaml"),
    ):
        result = box.run("contabo.sh", "install", "--password-hash", HASH, "--phone-ip", bad)
        assert result.returncode == 1 and why in result.stderr, (bad, result.stderr)
        assert bad not in result.stderr
    result = box.run("contabo.sh", "install", "--sink", "infisical")
    assert result.returncode == 1 and "unknown option" in result.stderr
    assert box.snapshot() == before


@needs_node
def test_contabo_rejects_a_wrong_node_checksum(box):
    box.as_contabo()
    box.fake_node_download(pin_matches=False)
    result = box.run("contabo.sh", "install", *VPS)
    assert result.returncode != 0 and "SHA256 mismatch" in result.stderr
    assert "uninstall --yes" in result.stderr and PHONE_IP not in result.stderr
    assert not (box.base / "node22").exists() and not list(box.units.iterdir())
    assert box.run("contabo.sh", "uninstall", "--yes").returncode == 0
    assert not box.base.exists()


# ---- install, start, uninstall ----------------------------------------------

@needs_node
def test_mac_round_trip(box):
    codex = box.home / ".codex"
    codex.mkdir()
    toml = codex / "config.toml"
    original = 'model = "m"\n\n[projects."/kept"]\ntrust_level = "trusted"\n'
    toml.write_text(original)

    first = box.run("mac.sh", "install", "--password-hash", HASH)
    assert first.returncode == 0, first.stdout + first.stderr
    assert HASH in (box.base / "home" / "config.json").read_text()
    run_sh = (box.base / "run.sh").read_text()
    assert run_sh.index("check-config") < run_sh.index('wait-address "') < run_sh.index("daemon run")
    assert 'config.json" 300 || exit 1' in run_sh
    assert "<key>SuccessfulExit</key><false/>" in (box.base / "com.mooniex.paseo.plist").read_text()
    assert not (box.home / "Library" / "LaunchAgents").exists(), "install must not arm login start"

    again = box.run("mac.sh", "install")
    assert again.returncode == 0 and "kept" in again.stdout

    assert box.run("mac.sh", "start").returncode == 0
    plist = box.home / "Library" / "LaunchAgents" / "com.mooniex.paseo.plist"
    assert plist.is_file() and "launchctl bootstrap" in box.log.read_text()
    assert box.run("mac.sh", "stop").returncode == 0 and not plist.exists()

    # Paseo opens a folder, Codex trusts it; someone else trusts another one meanwhile
    toml.write_text(original + '\n[projects."/opened"]\ntrust_level = "trusted"\n\n[projects."/other"]\ntrust_level = "trusted"\n')
    projects = box.base / "home" / "projects"
    projects.mkdir()
    (projects / "projects.json").write_text(json.dumps([{"rootPath": "/opened"}, {"rootPath": "/kept"}]))
    (box.base / "mine.txt").write_text("not made by the kit")

    listing = box.run("mac.sh", "uninstall")
    assert listing.returncode == 1 and (box.base / "app").exists()
    done = box.run("mac.sh", "uninstall", "--yes")
    assert done.returncode == 0, done.stderr
    assert sorted(p.name for p in box.base.iterdir()) == ["mine.txt"]
    left = toml.read_text()
    assert "/opened" not in left and "/kept" in left and "/other" in left
    assert box.run("mac.sh", "uninstall", "--yes").returncode == 0


@needs_node
def test_contabo_round_trip(box):
    dropin = box.units / "mooniex-paseo.service.d" / "path.conf"
    dropin.parent.mkdir()
    dropin.write_text("[Service]\nEnvironment=PATH=/old\n")
    box.as_contabo()
    box.fake_node_download()
    first = box.run("contabo.sh", "install", *VPS)
    assert first.returncode == 0, first.stdout + first.stderr
    lock_file = box.base / "port-lock.nft"
    assert lock_file.stat().st_mode & 0o777 == 0o600
    assert lock_file.read_text().splitlines() == [
        "add table inet mooniex_paseo",
        "flush table inet mooniex_paseo",
        "add chain inet mooniex_paseo input { type filter hook input priority -10; policy accept; }",
        'add rule inet mooniex_paseo input iifname "lo" tcp dport 6767 accept',
        f"add rule inet mooniex_paseo input ip saddr {PHONE_IP} tcp dport 6767 accept",
        "add rule inet mooniex_paseo input tcp dport 6767 drop",
    ]
    for path in box.base.rglob("*"):
        if path.is_file() and path != lock_file:
            assert PHONE_IP not in path.read_text(errors="ignore"), path
    config = json.loads((box.base / "home" / "config.json").read_text())
    assert config["daemon"]["auth"]["password"] == HASH
    assert not list(box.vault.iterdir()), "install never touches Infisical"
    again = box.run("contabo.sh", "install", "--phone-ip", PHONE_IP)
    assert again.returncode == 0 and "kept" in again.stdout

    unit = (box.units / "mooniex-paseo.service").read_text()
    assert "/root/.local/bin" in next(x for x in unit.splitlines() if x.startswith("Environment=PATH="))
    assert not dropin.parent.exists()     # it would hide the unit's own PATH
    for line in ("MemoryMax=2560M", "MemorySwapMax=256M", "OOMPolicy=continue", "OOMScoreAdjust=500",
                 "TasksMax=512", "CPUWeight=300", "StartLimitIntervalSec=0", "RestartSec=60", "ExecStartPre=/usr/bin/tmux list-sessions"):
        assert line in unit
    pre = [line.split("=", 1)[1] for line in unit.splitlines() if line.startswith("ExecStartPre=")]
    assert pre[0] == f"{box.bin}/nft -f {lock_file}", "the lock is first and has no '-' prefix"
    assert pre[-1] == f"{box.base}/node22/bin/node {box.base}/kit.mjs wait-address {box.base}/home/config.json 60"
    leftovers = "/usr/bin/bash /opt/MoonieXHQ/Agents/Core/scripts/paseo/stop-leftovers.sh"
    assert leftovers in pre, "before the daemon, and a failure stops the start (no '-' prefix)"
    assert unit.index(leftovers) < unit.index("ExecStart=") < unit.index("ExecStartPost=")
    assert PHONE_IP not in unit + first.stdout + first.stderr
    wake = (box.units / "mooniex-paseo-wake.service").read_text()
    assert "ExecStartPost=-/usr/bin/systemctl start --no-block mooniex-paseo-wake.service" in unit
    assert f"Environment=ORG_PASEO_HOME={box.base}/home" in wake and "Type=oneshot" in wake
    assert "ExecStart=/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m tools.paseo_ph restarted" in wake
    path_line = re.search(r"^Environment=PATH=(.*)$", unit, re.M).group(1)
    assert "node22" not in path_line
    assert f"ExecStart={box.base}/node22/bin/node " in unit
    assert "tmux new" not in unit and "start-server" not in unit

    (box.units / "org-lunar-x.service").write_text("keep")
    (box.tmp / "nft-loaded").touch()  # what ExecStartPre does under the real systemd
    started = box.run("contabo.sh", "start")
    assert started.returncode == 0, started.stderr
    assert f"{VPS_IP} 6767   must TIME OUT" in started.stdout and "phone" in started.stdout
    status = box.run("contabo.sh", "status")
    assert "port lock: loaded" in status.stdout and PHONE_IP not in started.stdout + status.stdout

    box.log.write_text("")
    stopped = box.run("contabo.sh", "stop")
    assert stopped.returncode == 0, stopped.stderr
    calls = box.log.read_text().splitlines()
    assert calls.index("systemctl disable --now mooniex-paseo.service") < calls.index("nft delete table inet mooniex_paseo")
    assert not (box.tmp / "nft-loaded").exists()

    (box.tmp / "nft-loaded").touch()
    removed = box.run("contabo.sh", "uninstall", "--yes")
    assert removed.returncode == 0 and PHONE_IP not in removed.stdout, removed.stderr
    assert not (box.tmp / "nft-loaded").exists()
    nft_calls = {line for line in box.log.read_text().splitlines() if line.startswith("nft")}
    assert all(line.endswith("table inet mooniex_paseo") for line in nft_calls), nft_calls
    assert [p.name for p in box.units.iterdir()] == ["org-lunar-x.service"]
    assert not box.base.exists()
    touched = {line.split()[-1] for line in box.log.read_text().splitlines() if line.startswith("systemctl")}
    assert touched <= {"mooniex-paseo.service", "mooniex-tmux-anchor.service", "daemon-reload"}


@needs_node
def test_tampered_manifest_removes_nothing(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("x")
    (base / "app").mkdir()
    manifest = base / "manifest.json"
    manifest.write_text(json.dumps({"base": str(base), "created": [str(base / "app"), str(victim)]}))
    assert kit("remove-files", str(manifest)).returncode == 1
    assert victim.exists() and (base / "app").exists()


@needs_node
@pytest.mark.parametrize("held", ["service", "port"])
def test_mac_stop_waits_for_the_daemon_to_end(box, held):
    # Measured 2026-12-23: an install right after "stopped" still saw the old daemon and kept the old password.
    install = ("mac.sh", "install", "--password-hash", HASH)
    assert box.run(*install).returncode == 0
    ticks, booted_out = box.tmp / "ticks", box.tmp / "booted-out"
    busy = f'[ -e {booted_out} ] || exit 0; echo x >> {ticks}; [ $(wc -l < {ticks}) -le 2 ] && exit 0; exit 1'
    gone = f'[ -e {booted_out} ] && exit 1; exit 0'
    box.fake("launchctl", f'case "$1" in print) {busy if held == "service" else gone} ;; bootout) touch {booted_out} ;; esac; exit 0')
    if held == "port":
        box.fake("lsof", busy)
    stopped = box.run("mac.sh", "stop")
    assert stopped.returncode == 0 and "stopped" in stopped.stdout, stopped.stderr
    assert ticks.read_text().count("x") == 3
    again = box.run(*install)
    assert again.returncode == 0 and "nothing changed" not in again.stdout


@needs_node
def test_contabo_stop_keeps_the_lock_when_the_daemon_stays_up(box):
    box.as_contabo()
    box.fake_node_download()
    assert box.run("contabo.sh", "install", *VPS).returncode == 0
    (box.tmp / "nft-loaded").touch()
    box.fake("systemctl", '[ "$1" = disable ] && exit 1; [ "$1" = is-active ] && exit 1; exit 0')
    for args in (("stop",), ("uninstall", "--yes")):
        assert box.run("contabo.sh", *args).returncode != 0, args
        assert (box.tmp / "nft-loaded").exists() and box.base.exists()


def _phones(*addresses):
    return [part for address in addresses for part in ("--phone-ip", address)]


@needs_node
@pytest.mark.parametrize("phones", [(PHONE_IP,), (PHONE_IP, PHONE2_IP), (PHONE_IP, PHONE2_IP, "100.64.0.55")])
def test_one_accept_rule_per_phone(box, phones):
    box.as_contabo()
    box.fake_node_download()
    result = box.run("contabo.sh", "install", "--password-hash", HASH, *_phones(*phones))
    assert result.returncode == 0, result.stderr
    rules = (box.base / "port-lock.nft").read_text().splitlines()
    assert rules[3].endswith('iifname "lo" tcp dport 6767 accept')
    assert rules[4:] == [
        *(f"add rule inet mooniex_paseo input ip saddr {p} tcp dport 6767 accept" for p in phones),
        "add rule inet mooniex_paseo input tcp dport 6767 drop",
    ]
    assert not any(p in result.stdout + result.stderr for p in phones)


@needs_node
@pytest.mark.parametrize("phones, why", [
    ((PHONE_IP, "192.168.1.5"), "number 2 is not a Tailscale IPv4"),
    ((PHONE_IP, f"{PHONE2_IP} {PHONE_IP}"), "number 2 is not a Tailscale IPv4"),
    ((PHONE_IP, PHONE_IP), "number 2 is given twice"),
    ((PHONE_IP, VPS_IP), "number 2 is a machine in config/hosts.yaml"),
    ((PHONE_IP, PHONE2_IP, "100.64.0.55", "100.64.0.66"), "at most 3"),
])
def test_a_bad_phone_among_several_refuses_everything(box, phones, why):
    box.as_contabo()
    box.fake_node_download()
    before = box.snapshot()
    for command in (("install", "--password-hash", HASH), ("make-passwords",)):
        result = box.run("contabo.sh", *command, *_phones(*phones))
        assert result.returncode == 1 and why in result.stderr, (command, result.stderr)
        assert not any(p in result.stdout + result.stderr for p in phones)
    assert box.snapshot() == before


def _make(box, *args):
    box.as_contabo()
    box.fake_node_download()
    return box.run("contabo.sh", "make-passwords", *args)


def _hashes(output: str) -> dict[str, str]:
    return dict(re.findall(r"^(mac|contabo|winbox) hash: (\S+)$", output, re.M))


def _expected(password: str) -> str:
    return "$2b$12$" + hashlib.sha256(password.encode()).hexdigest()[:53]


@needs_node
def test_make_passwords_prints_only_hashes(box):
    made = _make(box)
    assert made.returncode == 0, made.stdout + made.stderr
    hashes = _hashes(made.stdout)
    assert list(hashes) == ["mac", "contabo", "winbox"]
    passwords = {host: box.stored(host) for host in hashes}
    assert len(set(passwords.values())) == 3
    for host, password in passwords.items():
        assert re.fullmatch(PASSWORD, password) and hashes[host] == _expected(password)
        assert password not in made.stdout + made.stderr
        for path in [*box.base.rglob("*"), box.vault / "calls"]:
            assert not path.is_file() or password not in path.read_text(errors="ignore"), path
    calls = (box.vault / "calls").read_text().splitlines()
    assert calls[0] == "mkdir Agents-Core prod paseo"
    puts = [line for line in calls if line.startswith("put ")]
    assert len(puts) == 3
    assert puts[0].startswith("put Agents-Core prod PASEO_MAC_PASSWORD --stdin --path /paseo ")
    for meta in ("provider_name=self", "console_url=n/a", "scope=paseo-daemon-login", "expires=", "owner=cto"):
        assert f"--meta {meta}" in puts[0]
    # the same card then installs Contabo with its own hash
    installed = box.run("contabo.sh", "install", "--phone-ip", PHONE_IP, "--password-hash", hashes["contabo"])
    assert installed.returncode == 0, installed.stderr


@needs_node
def test_make_passwords_needs_rotate_for_an_existing_name(box):
    assert _make(box, "winbox").returncode == 0
    first = box.stored("winbox")
    assert sorted(p.name for p in box.vault.iterdir()) == ["PASEO_WINBOX_PASSWORD", "calls"]
    refused = box.run("contabo.sh", "make-passwords")
    assert refused.returncode == 1 and "--rotate" in refused.stderr and not _hashes(refused.stdout)
    assert sorted(p.name for p in box.vault.iterdir()) == ["PASEO_WINBOX_PASSWORD", "calls"], "nothing made"
    assert box.run("contabo.sh", "make-passwords", "winbox", "--rotate").returncode == 0
    assert box.stored("winbox") != first


@needs_node
@pytest.mark.parametrize("step, why", [("mkdir", "cannot write /paseo"), ("last4", "cannot check")])
def test_make_passwords_stops_when_infisical_is_not_usable(box, step, why):
    (box.vault / f"fail-{step}").touch()
    result = _make(box)
    assert result.returncode == 1 and why in result.stderr, result.stderr
    assert not _hashes(result.stdout) and "put " not in (box.vault / "calls").read_text()
    assert not box.base.exists()


@needs_node
def test_a_failed_put_prints_no_hash(box):
    (box.vault / "fail-PASEO_CONTABO_PASSWORD").touch()
    result = _make(box)
    assert result.returncode == 1 and "PASEO_CONTABO_PASSWORD was not stored" in result.stderr
    assert list(_hashes(result.stdout)) == ["mac"]
    assert "[redacted]" in result.stderr and not re.search(PASSWORD, result.stdout + result.stderr)
    assert not (box.vault / "PASEO_WINBOX_PASSWORD").exists()


@needs_node
def test_make_passwords_refuses_before_making_anything(box):
    result = _make(box, "--phone-ip", MAC_IP)
    assert result.returncode == 1 and "a machine in config/hosts.yaml" in result.stderr
    assert box.run("contabo.sh", "make-passwords", "laptop").returncode == 1
    box.fake("id", "echo 1000")
    assert "run as root" in box.run("contabo.sh", "make-passwords").stderr
    assert not list(box.vault.iterdir()) and not box.base.exists()


@needs_node
def test_make_passwords_stops_when_the_app_cannot_be_installed(box):
    box.as_contabo()
    box.fake_node_download(pin_matches=False)
    result = box.run("contabo.sh", "make-passwords")
    assert result.returncode != 0 and "SHA256 mismatch" in result.stderr
    assert not _hashes(result.stdout) and "put " not in (box.vault / "calls").read_text()


@needs_node
def test_wait_address(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"daemon": {"listen": "127.0.0.1:6767"}}))
    assert kit("wait-address", str(config), "0").returncode == 0
    config.write_text(json.dumps({"daemon": {"listen": f"{PHONE_IP}:6767"}}))
    late = kit("wait-address", str(config), "1")
    assert late.returncode == 1 and "Tailscale" in late.stderr


@needs_node
@pytest.mark.parametrize("script", ["mac.sh", "contabo.sh"])
def test_busy_port_blocks_start_not_install(box, script):
    args = []
    if script == "contabo.sh":
        box.as_contabo()
        box.fake_node_download()
        box.fake("ss", "echo 'LISTEN 0 0 x:6767'")
        args = list(VPS)
    else:
        box.fake("lsof", "exit 0")
        args = ["--password-hash", HASH]
    plan = box.run(script, "plan", *args)
    assert "NOTE: something already listens" in plan.stdout and "preflight: OK" in plan.stdout
    installed = box.run(script, "install", *args)
    assert installed.returncode == 0, installed.stderr
    assert "NOTE: something already listens" in installed.stdout
    started = box.run(script, "start")
    assert started.returncode == 1 and "is taken" in started.stderr


@needs_node
def test_npm_cache_is_inside_base_and_removed(box):
    assert box.run("mac.sh", "install", "--password-hash", HASH).returncode == 0
    assert f"--cache {box.base}/npm-cache" in (box.home / "npm.log").read_text()
    assert not (box.base / "npm-cache").exists()
    created = json.loads((box.base / "manifest.json").read_text())["created"]
    assert any(p.endswith("/npm-cache") for p in created)


@needs_node
def test_readme_card_runs_as_written(box):
    """The card unpacks only its `git archive` paths into a temp folder that is deleted afterwards."""
    readme = (KIT / "README.md").read_text()
    card = readme.split("## Contabo Run card", 1)[1].split("```\n")[1]
    card = card.replace("<sha>", "0123abc").replace("<phone-ip-1>", PHONE_IP).replace("<phone-ip-2>", PHONE2_IP)
    box.as_contabo()
    box.fake_node_download()
    # git archive of the sandbox repo: the paths after the sha
    box.fake("git", f'shift 4; cd {box.repo} && exec tar -cf - "$@"')
    tmp = box.tmp / "cards"
    tmp.mkdir()
    box.fake("mktemp", f"mkdir {tmp}/d && echo {tmp}/d")
    result = subprocess.run(["bash", "-c", card], env=box.env, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(_hashes(result.stdout)) == ["mac", "contabo", "winbox"] and not list(tmp.iterdir())
    config = json.loads((box.base / "home" / "config.json").read_text())
    assert config["daemon"]["auth"]["password"] == _hashes(result.stdout)["contabo"]
    for path in [*box.base.rglob("*"), *box.units.rglob("*")]:
        assert not path.is_symlink(), path
        assert not path.is_file() or str(tmp) not in path.read_text(errors="ignore"), path
    assert kit("check-config", str(box.base / "home" / "config.json")).returncode == 0


# ---- static -----------------------------------------------------------------

def test_shell_syntax_and_shellcheck():
    scripts = [str(KIT / name) for name in ("common.sh", "mac.sh", "contabo.sh")]
    for script in scripts:
        assert subprocess.run(["bash", "-n", script]).returncode == 0
    if shutil.which("shellcheck"):
        result = subprocess.run(["shellcheck", "-x", *scripts[1:]], cwd=ROOT, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout


def test_winbox_ps1_text_only():
    text = (KIT / "winbox.ps1").read_text()
    text.encode("ascii")
    code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#")).lower()
    for banned in ("terminal64", "mooniex-ea", "restart-computer", "shutdown", "stop-process",
                   "taskkill", "runas", "set-netfirewall", "disable-netfirewall", "-action allow", "-atstartup", "keychain", "$sink"):
        assert banned not in code, banned
    assert "-runlevel limited" in code and "npm.cmd" in code and "npm.ps1" not in code
    assert code.count("{") == code.count("}") and code.count("(") == code.count(")")
    assert "set-hash" in code and "--cache $npmcache" in code
    # Over ssh USERDOMAIN is the workgroup, which no task can be registered under.
    assert "-priority 5" in code   # 7 is low disk priority: starved by a Defender scan
    assert "userdomain" not in code and "windowsidentity]::getcurrent().name" in code
    assert "note: something already listens" in code and '$problems += "port:' not in code
    for command in ("plan", "install", "start", "stop", "status", "uninstall"):
        assert f'"{command}"' in code

    def function(name):
        return code.split(f"function {name} {{", 1)[1].split("\nfunction ", 1)[0]

    register, install, start, stop = (function(n) for n in ("register-paseotask", "install-paseo", "start-paseo", "stop-paseo"))
    assert code.count("-atlogon -user $user") == 1 and register.index("if ($atlogon) {") < register.index("new-scheduledtasktrigger")
    assert '$trigger.delay = "pt1m"' in register and "-restartcount" in register
    assert "register-paseotask\n" in install and "-atlogon" not in install and "start-scheduledtask" not in install
    assert "register-paseotask -atlogon" in start
    assert stop.index("register-paseotask }") < stop.index("daemon stop") < stop.index("stop-scheduledtask")
    assert 'wait-address `"$config`" 300' in install and "goto retry" in install
    assert "contains($app)" in code

    lock, blocked, check, uninstall = (function(n) for n in ("set-portlock", "get-blockedranges", "test-portlock", "uninstall-paseo"))
    assert '$lockname = "mooniexpaseoportlock"' in code and "$phonecount = 2" in code
    assert "$phones.count -ne $phonecount) { throw" in blocked and '$_.os -eq "ios"' in blocked and "$net.self.userid" in blocked
    assert "write-output" not in blocked and "write-output" not in check       # an address never reaches the output
    assert code.count("new-netfirewallrule") == 1 and "-direction inbound" in lock and "-action block" in lock
    assert "-protocol tcp -localport $port" in lock
    assert lock.index("get-blockedranges") < lock.index("remove-netfirewallrule") < lock.index("new-netfirewallrule") < lock.rindex("test-portlock")
    # Only our own rule, by name, is ever read or removed.
    assert code.count("get-netfirewallrule ") == code.count("get-netfirewallrule -name $lockname") == 3
    assert install.index("$problems.count -gt 0) { throw") < install.index("set-portlock") < install.index("install-app")
    assert start.index("test-portlock") < start.index("start-scheduledtask")
    assert stop.index("daemon stop") < stop.index("still shutting down") < stop.index('"stopped"')
    assert uninstall.index("stop-paseo") < uninstall.index("remove-netfirewallrule")
