"""Computer-use script kit (CEO 2026-12-15): the shared guards a zero-model script needs
before it touches a signed-in account or a desktop app.

Ported from MoonieX-LineAutomation (agent/antiban.py, user_activity.py, blocking_procs.py,
pixel_verify.py, state.py), not imported: projects talk only through APIs. Design and the
rules each module keeps: docs/design/desktop-ops.md.

    pacing.py      caps, human-like jitter, quiet hours
    yield_guard.py stop when a human is at the machine or a blocking process runs
    ledger.py      one lock per account + SQLite ledger ("sending" before any action)
    verify.py      prove an action landed before the ledger says done
    daily_card.py  one "unsure" card a day, never one per item

stdlib only (Pillow is imported lazily, only by verify.changed_pixels).
"""
