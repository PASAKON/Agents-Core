"""scripts/paseo: the Paseo install kit (mac.sh, contabo.sh, winbox.ps1, kit.mjs).

Everything runs on a copy of the kit inside tmp_path, with fake tailscale / df / npm /
launchctl / systemctl / security on PATH and a temporary HOME. Nothing on this machine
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

FAKE_NPM = r"""#!/bin/sh
# stands in for `npm ci`: the few files the kit touches afterwards
echo "npm $*" >> "$HOME/npm.log"
while [ $# -gt 0 ]; do [ "$1" = --cache ] && mkdir -p "$2" && echo x > "$2/blob"; shift; done
n=node_modules
mkdir -p $n/@getpaseo/server $n/@getpaseo/cli/bin $n/node-pty/scripts $n/esbuild
printf '{"type":"module","exports":{"./auth":"./auth.js"}}' > $n/@getpaseo/server/package.json
printf 'import {createHash} from "node:crypto";\nexport const hashDaemonPassword = (p) => "$2b$12$" + createHash("sha256").update(p).digest("hex").slice(0, 53);\n' > $n/@getpaseo/server/auth.js
: > $n/@getpaseo/cli/bin/paseo
: > $n/node-pty/scripts/prebuild.js
: > $n/node-pty/scripts/post-install.js
: > $n/esbuild/install.js
printf 'exports.spawn = () => ({ onExit: (f) => f({ exitCode: 0 }) });\n' > $n/node-pty/index.js
"""


class Sandbox:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.repo = tmp / "repo"
        shutil.copytree(KIT, self.repo / "scripts" / "paseo")
        (self.repo / "config").mkdir()
        (self.repo / "config" / "hosts.yaml").write_text(
            f"hosts:\n  mac:\n    mesh_ssh: u@{MAC_IP}\n  contabo:\n    mesh_ssh: root@{VPS_IP}\n"
        )
        (self.repo / "tools").mkdir()
        self.stored = tmp / "stored-secret"
        (self.repo / "tools" / "infisical_setup.py").write_text(
            "import sys\n"
            f"open({str(self.stored)!r}, 'w').write(sys.stdin.read())\n"
            f"open({str(self.stored) + '.argv'!r}, 'w').write(' '.join(sys.argv[1:]))\n"
            "print('last4 would be here')\n"
        )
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
        }
        self.fake("tailscale", f"echo {MAC_IP}")
        self.df(used=50, free_gb=40)
        self.fake("npm", FAKE_NPM, raw=True)
        self.fake("uname", '[ "$1" = -m ] && echo x86_64 || echo Darwin')
        self.fake("sysctl", "echo 8589934592")
        self.fake("lsof", "exit 1")
        self.fake("launchctl", f'echo "launchctl $*" >> {self.log}; [ "$1" = print ] && exit 1; exit 0')
        self.keychain = tmp / "keychain"
        # one file per entry: <keychain> for this Mac's own, <keychain>-contabo / -winbox for others
        self.fake(
            "security",
            f"""entry() {{ printf '%s' "{self.keychain}${{1#mooniex-paseo}}"; }}
case "$1" in
  -i) read -r _ _ _ name _ _ _ value; echo "$value" > "$(entry "$name")" ;;
  find-generic-password) cat "$(entry "$3")" ;;
  delete-generic-password) rm -f "$(entry "$3")" ;;
esac""",
        )

    def fake(self, name: str, body: str, raw: bool = False) -> None:
        path = self.bin / name
        path.write_text(body if raw else f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def df(self, used: int, free_gb: int) -> None:
        kb = free_gb * 1048576
        self.fake("df", f"echo header; echo '/dev/x 999999999 1 {kb} {used}% /'")

    def as_contabo(self) -> None:
        self.fake("tailscale", f"echo {VPS_IP}")
        self.fake("uname", '[ "$1" = -m ] && echo x86_64 || echo Linux')
        self.fake("id", "echo 0")
        self.fake("ss", "exit 0")
        self.fake("tmux", "exit 0")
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
    if script == "contabo.sh":
        assert "install would REFUSE" in result.stdout
        result = box.run(script, "plan", "--password-hash", HASH)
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
    _refused(box, "contabo.sh", "mac.sh make-password contabo")
    before = box.snapshot()
    for bad in ("secret", HASH[:-1], HASH + "x", HASH.replace("$12$", "$04$"), f"'{HASH}'"):
        result = box.run("contabo.sh", "install", "--password-hash", bad)
        assert result.returncode == 1 and "not a bcrypt" in result.stderr, bad
    result = box.run("contabo.sh", "install", "--sink", "infisical")
    assert result.returncode == 1 and "CEO decision" in result.stderr
    assert box.snapshot() == before


@needs_node
def test_contabo_rejects_a_wrong_node_checksum(box):
    box.as_contabo()
    box.fake_node_download(pin_matches=False)
    result = box.run("contabo.sh", "install", "--password-hash", HASH)
    assert result.returncode != 0 and "SHA256 mismatch" in result.stderr
    assert "uninstall --yes" in result.stderr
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

    first = box.run("mac.sh", "install")
    assert first.returncode == 0, first.stdout + first.stderr
    password = box.keychain.read_text().strip()
    assert re.fullmatch(r"(\w{5}-){3}\w{5}", password)
    config = (box.base / "home" / "config.json").read_text()
    assert password not in first.stdout + first.stderr + config
    assert '"password": "$2b$12$' in config
    for path in box.base.rglob("*"):
        assert not path.is_file() or password not in path.read_text(errors="ignore"), path
    assert not (box.home / "Library" / "LaunchAgents").exists(), "install must not arm login start"

    again = box.run("mac.sh", "install")
    assert again.returncode == 0 and "kept" in again.stdout
    assert box.keychain.read_text().strip() == password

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
    assert not box.keychain.exists()
    left = toml.read_text()
    assert "/opened" not in left and "/kept" in left and "/other" in left
    assert box.run("mac.sh", "uninstall", "--yes").returncode == 0


@needs_node
def test_contabo_round_trip(box):
    box.as_contabo()
    box.fake_node_download()
    first = box.run("contabo.sh", "install", "--password-hash", HASH)
    assert first.returncode == 0, first.stdout + first.stderr
    config = json.loads((box.base / "home" / "config.json").read_text())
    assert config["daemon"]["auth"]["password"] == HASH
    assert not box.stored.exists(), "the hash sink makes no password on this machine"
    again = box.run("contabo.sh", "install")
    assert again.returncode == 0 and "kept" in again.stdout

    unit = (box.units / "mooniex-paseo.service").read_text()
    for line in ("MemoryMax=2560M", "MemorySwapMax=256M", "OOMPolicy=continue", "OOMScoreAdjust=500",
                 "TasksMax=512", "CPUWeight=50", "StartLimitIntervalSec=0", "RestartSec=60", "ExecStartPre=/usr/bin/tmux list-sessions"):
        assert line in unit
    path_line = re.search(r"^Environment=PATH=(.*)$", unit, re.M).group(1)
    assert "node22" not in path_line
    assert f"ExecStart={box.base}/node22/bin/node " in unit
    assert "tmux new" not in unit and "start-server" not in unit

    (box.units / "org-lunar-x.service").write_text("keep")
    assert box.run("contabo.sh", "start").returncode == 0
    assert box.run("contabo.sh", "uninstall", "--yes").returncode == 0
    assert [p.name for p in box.units.iterdir()] == ["org-lunar-x.service"]
    assert not box.base.exists()
    touched = {line.split()[-1] for line in box.log.read_text().splitlines() if line.startswith("systemctl")}
    assert touched <= {"mooniex-paseo.service", "daemon-reload"}


@needs_node
def test_failing_password_store_leaves_no_login(box):
    box.as_contabo()
    box.fake_node_download()
    box.env["PASEO_INFISICAL_PROJECT"] = "Paseo-Hosts"
    (box.repo / "tools" / "infisical_setup.py").write_text("import sys; sys.stderr.write(sys.stdin.read()); sys.exit(3)\n")
    result = box.run("contabo.sh", "install", "--sink", "infisical")
    assert result.returncode != 0 and "exit 3" in result.stderr
    assert not re.search(r"(\w{5}-){3}\w{5}", result.stdout + result.stderr)
    assert "password" not in json.loads((box.base / "home" / "config.json").read_text())["daemon"].get("auth", {})
    assert not list(box.units.iterdir())
    assert box.run("contabo.sh", "start").returncode == 1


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
def test_contabo_infisical_sink(box):
    box.as_contabo()
    box.fake_node_download()
    box.env["PASEO_INFISICAL_PROJECT"] = "Paseo-Hosts"
    result = box.run("contabo.sh", "install", "--sink", "infisical")
    assert result.returncode == 0, result.stdout + result.stderr
    password = box.stored.read_text().strip()
    argv = Path(f"{box.stored}.argv").read_text()
    assert argv.startswith("put Paseo-Hosts prod PASEO_CONTABO_PASSWORD --stdin")
    assert password and password not in argv + result.stdout + result.stderr


@needs_node
def test_make_password_prints_only_the_hash(box):
    early = box.run("mac.sh", "make-password", "contabo")
    assert early.returncode == 1 and "install the Mac kit first" in early.stderr
    assert box.run("mac.sh", "install").returncode == 0
    own = box.keychain.read_text()
    made = box.run("mac.sh", "make-password", "contabo")
    assert made.returncode == 0, made.stderr
    entry = Path(f"{box.keychain}-contabo")
    password = entry.read_text().strip()
    assert re.fullmatch(r"(\w{5}-){3}\w{5}", password) and password not in made.stdout + made.stderr
    expected = "$2b$12$" + hashlib.sha256(password.encode()).hexdigest()[:53]
    assert f"--password-hash '{expected}'" in made.stdout and "| pbcopy" in made.stdout
    assert box.keychain.read_text() == own

    refused = box.run("mac.sh", "make-password", "contabo")
    assert refused.returncode == 1 and "--rotate-password" in refused.stderr
    assert entry.read_text().strip() == password
    assert box.run("mac.sh", "make-password", "contabo", "--rotate-password").returncode == 0
    assert entry.read_text().strip() != password
    assert box.run("mac.sh", "make-password", "winbox").returncode == 0
    assert box.run("mac.sh", "make-password", "mac").returncode == 1

    others = [entry, Path(f"{box.keychain}-winbox"), box.keychain]
    assert box.run("mac.sh", "uninstall").returncode == 1
    assert box.run("mac.sh", "uninstall", "--yes", "--keep-home").returncode == 0
    assert all(p.exists() for p in others)
    assert box.run("mac.sh", "uninstall", "--yes").returncode == 0
    assert not any(p.exists() for p in others) and not box.base.exists()


@needs_node
@pytest.mark.parametrize("script", ["mac.sh", "contabo.sh"])
def test_busy_port_blocks_start_not_install(box, script):
    args = []
    if script == "contabo.sh":
        box.as_contabo()
        box.fake_node_download()
        box.fake("ss", "echo 'LISTEN 0 0 x:6767'")
        args = ["--password-hash", HASH]
    else:
        box.fake("lsof", "exit 0")
    plan = box.run(script, "plan", *args)
    assert "NOTE: something already listens" in plan.stdout and "preflight: OK" in plan.stdout
    installed = box.run(script, "install", *args)
    assert installed.returncode == 0, installed.stderr
    assert "NOTE: something already listens" in installed.stdout
    started = box.run(script, "start")
    assert started.returncode == 1 and "is taken" in started.stderr


@needs_node
def test_npm_cache_is_inside_base_and_removed(box):
    assert box.run("mac.sh", "install").returncode == 0
    assert f"--cache {box.base}/npm-cache" in (box.home / "npm.log").read_text()
    assert not (box.base / "npm-cache").exists()
    created = json.loads((box.base / "manifest.json").read_text())["created"]
    assert any(p.endswith("/npm-cache") for p in created)


@needs_node
def test_contabo_runs_from_an_unpacked_card_folder(box):
    """The README's card unpacks only these paths into a temp folder that is deleted afterwards."""
    readme = (KIT / "README.md").read_text()
    assert "archive <sha> scripts/paseo config/hosts.yaml tools/infisical_setup.py | tar -x" in readme
    box.as_contabo()
    box.fake_node_download()
    card = box.tmp / "card-folder"
    for name in ("scripts/paseo", "config/hosts.yaml", "tools/infisical_setup.py"):
        source, target = box.repo / name, card / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target) if source.is_dir() else shutil.copy(source, target)

    def run(*args):
        return subprocess.run(["bash", str(card / "scripts/paseo/contabo.sh"), *args],
                              env=box.env, capture_output=True, text=True, timeout=60)

    result = run("install", "--password-hash", HASH)
    assert result.returncode == 0, result.stdout + result.stderr
    for path in [*box.base.rglob("*"), *box.units.rglob("*")]:
        assert not path.is_symlink(), path
        assert not path.is_file() or str(card) not in path.read_text(errors="ignore"), path
    shutil.rmtree(card)
    assert (box.base / "kit.mjs").is_file()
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
                   "taskkill", "runas", "new-netfirewallrule", "-atlogon", "-atstartup"):
        assert banned not in code, banned
    assert "-runlevel limited" in code and "npm.cmd" in code and "npm.ps1" not in code
    assert code.count("{") == code.count("}") and code.count("(") == code.count(")")
    assert '[string]$sink = "hash"' in code and "set-hash" in code and "--cache $npmcache" in code
    assert "note: something already listens" in code and '$problems += "port' not in code
    for command in ("plan", "install", "start", "stop", "status", "uninstall"):
        assert f'"{command}"' in code
