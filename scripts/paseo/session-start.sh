#!/usr/bin/env bash
# SessionStart hook of a Project Head under Paseo: a short pointer to its role,
# brief and state file (the role doc is too long for hook context), and the
# conversation's id for the hub row.
exec python3 "$(dirname "${BASH_SOURCE[0]}")/ph_pointer.py"
