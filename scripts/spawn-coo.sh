#!/usr/bin/env bash
# Compatibility wrapper: canonical script is scripts/spawn-cos.sh.
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/spawn-cos.sh" "$@"
