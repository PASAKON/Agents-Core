#!/usr/bin/env bash
# Hand the COS/COO session (unix user `sompong`) the DSN of its limited hub role, as one file in /run.
#
# Run by mooniex-sompong.service at start, as root, under
#   tools/infisical_setup.py run Org-Coo prod --as contabo -- bash scripts/cos-org-db-cred.sh
# so ORG_DB_URL arrives in this process's environment from Infisical and nowhere else.
#
# Test seams: COS_CRED_DIR (fallback COO_CRED_DIR), SOMPONG_USER,
#             COS_CRED_CHOWN (fallback COO_CRED_CHOWN=0 to skip chown when not root).
set -euo pipefail
DIR="${COS_CRED_DIR:-${COO_CRED_DIR:-/run/sompong-coo}}"
RUN_USER="${SOMPONG_USER:-sompong}"
CHOWN_FLAG="${COS_CRED_CHOWN:-${COO_CRED_CHOWN:-1}}"
OUT="$DIR/org-db.url"

die() { echo "coo-org-db-cred: $*" >&2; exit 1; }

[ -n "${ORG_DB_URL:-}" ] || die "ORG_DB_URL is not set (Infisical Org-Coo/prod empty or not read)"
case "$ORG_DB_URL" in
  postgresql://*|postgres://*) ;;
  *) die "ORG_DB_URL is not a postgres DSN" ;;
esac

[ -d "$DIR" ] && [ ! -L "$DIR" ] || die "$DIR is not a directory"
if [ "$CHOWN_FLAG" = "1" ]; then
  [ "$(stat -c %u "$DIR")" = "0" ] || die "$DIR must be root's"
fi

umask 077
TMP="$(mktemp "$DIR/.org-db.XXXXXX")"
trap 'rm -f "$TMP"' EXIT
printf '%s' "$ORG_DB_URL" >"$TMP"
if [ "$CHOWN_FLAG" = "1" ]; then
  chown "root:$RUN_USER" "$TMP"
fi
chmod 0440 "$TMP"
mv -f "$TMP" "$OUT"
trap - EXIT
echo "coo-org-db-cred: wrote $OUT (root:$RUN_USER 0440)"
