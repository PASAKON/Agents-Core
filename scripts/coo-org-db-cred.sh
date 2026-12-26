#!/usr/bin/env bash
# Compatibility wrapper: canonical script is scripts/cos-org-db-cred.sh.
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cos-org-db-cred.sh" "$@"
