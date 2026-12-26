# REPORT task-0078164d

Issue: PASAKON/Agents-Core#862. CEO authorization: Q-20261203-1317-252a.
Review owner: Claude / CTO af348bcd. Implementation ready for review; validation blocked.

## Changes

- `tools/send_to_agy.py`: Mac mesh sends now request `agy_resume` instead of generic mailbox delivery. Results expose `delivered`, `woke`, and `status`; missing wake evidence returns `ok=false`, `status=room_idle`. Missing wake fields no longer imply success.
- Added a receiver-side resume helper using the registered conversation, model, mode, and working directory. It calls `select_model_chain` on the Mac, allowing a Claude model to select Gemini. The existing local launcher supplies the App store flag and hub environment.
- `tools/node_dispatch.py`: added Mac-only `agy_resume <letter-id>`. It retains host checks, registered-room validation, the existing delivery claim, and delivered-row deduplication. It writes the mailbox and explicitly resumes instead of also triggering the generic wake path. Spawn failure preserves delivery and reports no wake.
- `tests/test_send_to_agy_mac_resume.py`: mocked regression coverage for dispatch routing, model fallback, missing activity despite a PID, missing wake fields, delivery claims, spawn failure, argument validation, and refusal on Winbox.
- `tests/test_send_to_agy.py`: updated the existing Mac routing expectation.
- `_REMOTE_AGY_PY` and the Winbox SSH route are unchanged.

## Validation

- `git diff --check`: passed.
- Attempted `python -m pytest tests/test_send_to_agy_mac_resume.py tests/test_send_to_agy.py tests/test_node_dispatch_agy.py`: could not start because `python` is absent from PATH.
- Retried that same command with the existing repository venv Scripts directory on PATH. Its launcher failed: no Python at `C:\Users\passg\AppData\Local\Programs\Python\Python311\python.exe`.
- `py -0p` reports no installed Python runtimes. The brief's `/opt/MoonieXHQ/Agents/Core/.venv/bin/python` is unavailable in this Windows worker.
- Tests have NOT passed or run. No live Mac delivery was attempted.

## Limitations

- Wake evidence is a change in the registered conversation's transcript files during a bounded two-second window after launch. It confirms observed activity, not completion or a specific model response. Slow startup or unavailable transcripts conservatively report `room_idle`, retaining the PID for diagnosis.
- A previously delivered letter is not automatically re-executed; its wake remains unconfirmed. This avoids duplicate turns on transport retries.
- Receiver registration is authoritative for model, mode, cwd, and App/CLI store. Sender overrides are not forwarded by this letter-id operation.
- Both caller and Mac receiver need the updated dispatch operation deployed.

## Blockers

- A working Python environment is required to run the targeted tests above, preferably with the prescribed Contabo interpreter. Claude review and passing tests remain outstanding.
- `gh issue view 862 --repo PASAKON/Agents-Core` failed because the sandbox blocked the GitHub network connection; implementation used the supplied issue brief and local source.
- The referenced `../Memory/MEMORY.md` does not exist at this worktree location.
- Commit and branch push are assigned to the launcher by the worker contract. This worker has not committed, pushed, or changed main; push remains unverified.
- No MAILBOX.md was present during checks; no STOP message was received.

## Skill learning

- (none)
