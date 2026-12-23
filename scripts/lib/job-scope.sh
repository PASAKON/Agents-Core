#!/usr/bin/env bash
# A memory limit of its own for what a session's Bash tool starts (host flag ORG_JOB_SCOPE).
#
# A session's scope (ORG_SESSION_SCOPE) holds Claude and every job it starts. On 2026-12-23 one
# render job kept CMO's scope above MemoryHigh: the kernel throttled every process in it, Claude
# included, and the room answered nothing for about 50 minutes. Nothing was killed, because
# MemoryHigh only slows. So a job runs in a slice outside the session's scope, with a hard limit
# and little swap: over it the kernel kills in that slice only, and Claude reads the exit code.
#
# Sourced by a launcher: job_scope_setup <role> <session id>, before claude starts.
# Run by Claude Code as CLAUDE_CODE_SHELL_PREFIX: one argument, the command line. Claude Code
# sends hooks and MCP servers through the prefix too; those stay in the session's scope.
#
# ORG_JOB_MEM_MAX (2048M) and ORG_JOB_SWAP_MAX (512M) are for all jobs of one session together. The kernel
# kills the biggest process first, so a new job that runs away can cost an older, bigger one.

JOB_SCOPE_SH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/job-scope.sh"

job_scope_setup() {
  org_flag ORG_JOB_SCOPE && [ "$(id -u)" = "0" ] && command -v systemd-run >/dev/null 2>&1 || return 0
  local slice="orgjobs-$1_$2.slice"
  if ! systemctl set-property --runtime "$slice" \
      "MemoryMax=${ORG_JOB_MEM_MAX:-2048M}" "MemorySwapMax=${ORG_JOB_SWAP_MAX:-512M}"; then
    echo "job-scope: no memory limit for the jobs of $1-$2; they share the session's" >&2
    return 0
  fi
  export ORG_JOB_SLICE="$slice"
  export CLAUDE_CODE_SHELL_PREFIX="$JOB_SCOPE_SH"
}

[ "${BASH_SOURCE[0]}" = "$0" ] || return 0

# Only the Bash tool's command line loads a shell snapshot first (checked with claude 2.1.357).
case "${1:0:400}" in
  *shell-snapshots/*) ;;
  *) exec /bin/bash -c "$1" ;;
esac
started=""
[ -z "${ORG_JOB_SLICE:-}" ] || started="$(mktemp 2>/dev/null)"
[ -n "$started" ] || exec /bin/bash -c "$1"
# The job removes the file first. File still there = systemd-run never started it, so it can be
# run without a limit and cannot run twice.
# The description is fixed: the default is the whole command line, and systemd logs it.
job="${ORG_JOB_SLICE#orgjobs-}"
# shellcheck disable=SC2016
systemd-run --scope --quiet --collect --slice="$ORG_JOB_SLICE" --description="org job ${job%.slice}" -- \
  /bin/bash -c 'rm -f -- "$1"; exec /bin/bash -c "$2"' job "$started" "$1"
rc=$?
if [ -e "$started" ]; then
  rm -f -- "$started"
  echo "job-scope: systemd-run did not start; the command runs without its own memory limit" >&2
  exec /bin/bash -c "$1"
fi
exit "$rc"
