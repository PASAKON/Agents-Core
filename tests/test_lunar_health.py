"""tools/lunar_health.py: fake browser probe, fake process table, fake signals."""
from __future__ import annotations

import signal

import pytest

from tools import lunar_health as h

ROOT = h.LIVE_ROOT
PY = str(ROOT / ".venv/bin/python")
GATEWAY = "/system.slice/org-lunar-gateway.service"
COMMENT = (PY, str(ROOT / "tools/bl_comment_reply.py"), "--delta", "--live")
DM = (PY, "-m", "tools.bl_dm", "followup", "--live")
CHROME = ("/synthetic/chrome", "--headless=new", "--remote-debugging-port=9282",
          f"--user-data-dir={h.PROFILE}", "https://example.invalid/")

LAUNCH = ["node", "scripts/relay-home.mjs", "launch", "tiktok-bl"]


class Table:
    def __init__(self, *procs, ignore_term=()):
        self.procs, self.signals, self.ignore_term = list(procs), [], set(ignore_term)

    def lister(self):
        return list(self.procs)

    def kill(self, pid, sig):
        self.signals.append((pid, sig))
        if not (sig == signal.SIGTERM and pid in self.ignore_term):
            self.procs = [p for p in self.procs if p.pid != pid]


def proc(pid, argv, age=3600, cgroup=GATEWAY):
    return h.Proc(pid, tuple(argv), age, cgroup, start_ticks=pid)


def check(tmp_path, table, *, answers=True, act=False, spawned=None):
    return h.run_check(tmp_path / "health.json", act=act, probe=lambda: answers, lister=table.lister,
                       kill=table.kill, sleep=lambda _s: None,
                       spawn=lambda cmd, cwd: (spawned if spawned is not None else []).append((cmd, cwd)))


@pytest.mark.parametrize("argv", [COMMENT, DM])
def test_an_old_lunar_job_is_matched(argv):
    assert h.is_lunar_job(proc(1, argv))


@pytest.mark.parametrize("p", [
    proc(1, COMMENT, cgroup="/system.slice/org-tmux.scope"),                 # run by hand in a pane
    proc(2, DM, cgroup="/system.slice/org-bl-dm.service"),                   # another service
    proc(3, (PY, str(ROOT / "tools/lunar_gateway_api.py"))),                 # the gateway itself
    proc(4, ("/usr/bin/python3", *COMMENT[1:])),                             # another interpreter
    proc(5, ("bash", "-c", " ".join(COMMENT))),                              # a shell naming the job
    proc(6, (PY, "-m", "pytest", "tests/test_bl_comment_reply.py")),
    proc(7, (PY, "/synthetic/worktree/tools/bl_comment_reply.py")),          # another session's copy
    proc(8, (PY, "-m", "tools.bl_dm", "report")),
])
def test_nothing_else_is_matched(p):
    assert not h.is_lunar_job(p)


def test_report_only_signals_nothing_and_starts_nothing(tmp_path):
    table, spawned = Table(proc(10, COMMENT), proc(11, DM, age=60), proc(20, CHROME)), []
    check(tmp_path, table, answers=False, spawned=spawned)
    res = check(tmp_path, table, answers=False, spawned=spawned)
    assert res["chrome"]["restart"] == "wanted (report only)" and [j["pid"] for j in res["old_jobs"]] == [10]
    assert table.signals == [] and spawned == [] and res["ok"] is False


def test_one_failed_check_is_not_enough_and_a_good_one_resets(tmp_path):
    table, spawned = Table(proc(20, CHROME)), []
    assert check(tmp_path, table, answers=False, act=True, spawned=spawned)["chrome"]["restart"] == "not needed"
    check(tmp_path, table, answers=True, act=True, spawned=spawned)
    assert check(tmp_path, table, answers=False, act=True, spawned=spawned)["chrome"]["failed_in_a_row"] == 1
    assert table.signals == [] and spawned == []


def test_two_failures_restart_the_browser_with_the_fixed_launcher(tmp_path):
    other = ("/synthetic/chrome", "--remote-debugging-port=9285", "--user-data-dir=/synthetic/other")
    child = (*CHROME, "--type=renderer")
    table, spawned = Table(proc(20, CHROME), proc(21, child), proc(30, other)), []
    check(tmp_path, table, answers=False, act=True, spawned=spawned)
    res = check(tmp_path, table, answers=False, act=True, spawned=spawned)
    assert table.signals == [(20, signal.SIGTERM)]
    # never the command line found in the process table: any local user can choose that one
    assert len(spawned) == 1 and spawned[0][0][-4:] == LAUNCH and spawned[0][1] == str(h.CONSOLE)
    assert res["chrome"]["restart"] == "started again with the same profile"
    assert check(tmp_path, table, answers=False, act=True, spawned=spawned)["chrome"]["failed_in_a_row"] == 1


def test_with_no_browser_running_the_console_home_is_launched(tmp_path):
    table, spawned = Table(), []
    check(tmp_path, table, answers=False, act=True, spawned=spawned)
    check(tmp_path, table, answers=False, act=True, spawned=spawned)
    assert len(spawned) == 1 and spawned[0][0][-4:] == LAUNCH and spawned[0][1] == str(h.CONSOLE)


def test_act_stops_only_old_jobs_and_escalates_to_sigkill(tmp_path):
    table = Table(proc(10, COMMENT), proc(11, DM, age=60), proc(12, COMMENT, cgroup="/x/org-tmux.scope"),
                  ignore_term={10})
    res = check(tmp_path, table, act=True)
    assert table.signals == [(10, signal.SIGTERM), (10, signal.SIGKILL)]
    assert res["old_jobs"][0]["stopped"] is True


def test_a_reused_pid_is_not_signalled():
    table = Table(h.Proc(10, COMMENT, 1, GATEWAY, start_ticks=999))
    assert h.stop_process(h.Proc(10, COMMENT, 3600, GATEWAY, start_ticks=10),
                          lister=table.lister, kill=table.kill, sleep=lambda _s: None)
    assert table.signals == []


def test_the_process_table_reader_parses_a_fake_proc(tmp_path):
    (tmp_path / "uptime").write_text("1000.0 1.0\n")
    d = tmp_path / "42"
    d.mkdir()
    (d / "cmdline").write_bytes(b"a\0b c\0")
    (d / "stat").write_text("42 (na me) S " + " ".join(["0"] * 18) + " 100 0\n")
    (d / "cgroup").write_text(f"0::{GATEWAY}\n")
    [p] = h.list_processes(tmp_path)
    assert p.argv == ("a", "b c") and p.cgroup == GATEWAY and p.start_ticks == 100 and 990 < p.age_s <= 1000
