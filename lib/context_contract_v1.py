"""Canonical Context Envelope v1 & mock carrier adapters (D012 P1, Q-20270102-1022-7b80).

Zero live hook/wrapper edits: defines the deterministic ``ContextEnvelopeV1`` builder,
reference carrier adapters with explicit limits and fail-closed validation, and the
zero-prose provenance record builder.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence

from lib import org_identity

ENVELOPE_VERSION = "1.0"
LESSONS_MAX_CHARS = 2400

REQUIRED_ENVELOPE_FIELDS: tuple[str, ...] = (
    "envelope_version",
    "role_identity",
    "org_policy_pointers",
    "checkpoint_ref",
    "memory_knowledge_refs",
    "task_approval_state",
    "tool_permission_contract",
    "lifecycle_contract",
    "lessons_top20",
)

FAIL_CLOSED_REASON_CODES: frozenset[str] = frozenset({
    "missing_required_field",
    "carrier_size_exceeded",
    "unsupported_required_capability",
})


class ContextContractFailClosedError(ValueError):
    """Raised when an adapter cannot safely carry a required field or exceeds its byte limit."""

    def __init__(self, reason_code: str, harness: str, detail: str = "") -> None:
        if reason_code not in FAIL_CLOSED_REASON_CODES:
            raise ValueError(f"unknown fail-closed reason code: {reason_code!r}")
        self.reason_code = reason_code
        self.harness = harness
        self.detail = detail
        msg = f"{reason_code} ({harness})" + (f": {detail}" if detail else "")
        super().__init__(msg)


def canonical_json(data: dict[str, Any]) -> str:
    """Serialize deterministically so identical inputs always yield identical bytes."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def envelope_sha256(data: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def _dedup_list(items: Sequence[Any] | None) -> list[str]:
    if not items:
        return []
    return list(dict.fromkeys(str(x).strip() for x in items if str(x).strip()))


def build_context_envelope_v1(
    *,
    role: str,
    session_id: str = "",
    checkpoint_ref: dict[str, Any] | None = None,
    memory_knowledge_refs: Sequence[str] = (),
    task_approval_state: dict[str, Any] | None = None,
    tool_permission_contract: dict[str, Any] | None = None,
    lifecycle_contract: dict[str, Any] | None = None,
    lessons_top20: str = "",
    optional_extensions: dict[str, Any] | None = None,
    role_charter_path: str | None = None,
    handoff_state_path: str | None = None,
    universal_rules_path: str = "AGENTS.md",
) -> dict[str, Any]:
    """Build one deterministic ``ContextEnvelopeV1`` dict sourced from ``lib.org_identity``."""
    canon = org_identity.resolve_role_alias(role)
    if not canon:
        raise ContextContractFailClosedError("missing_required_field", "envelope", "role")

    card_text = org_identity.format_identity_card(canon, session_id)
    role_identity = {
        "role_key": canon,
        "ui_label": org_identity.role_ui_label(canon),
        "persona": org_identity.persona_for(canon),
        "reports_to": org_identity.role_reports_to(canon),
        "duties": list(org_identity.role_top_duties(canon)),
        "authority_limits": org_identity.role_authority_boundaries(canon),
        "card_text": card_text,
    }
    org_policy_pointers = {
        "role_charter_path": role_charter_path or f"roles/{canon}.md",
        "handoff_state_path": (
            handoff_state_path
            if handoff_state_path is not None
            else (f"state/handoff/{canon}-{session_id}.md" if session_id else "")
        ),
        "universal_rules_path": str(universal_rules_path or "AGENTS.md"),
    }

    ckpt = checkpoint_ref if isinstance(checkpoint_ref, dict) else {}
    norm_checkpoint = {
        "checkpoint_id": str(ckpt.get("checkpoint_id") or ""),
        "from_harness": str(ckpt.get("from_harness") or ""),
        "head_sha": str(ckpt.get("head_sha") or ""),
        "pending_run_cards": _dedup_list(ckpt.get("pending_run_cards")),
        "completed_card_ids_do_not_replay": _dedup_list(ckpt.get("completed_card_ids_do_not_replay")),
    }

    tstate = task_approval_state if isinstance(task_approval_state, dict) else {}
    norm_task = {
        "task_id": str(tstate.get("task_id") or ""),
        "state": str(tstate.get("state") or "idle"),
        "pending_approvals": _dedup_list(tstate.get("pending_approvals")),
    }

    perms = tool_permission_contract if isinstance(tool_permission_contract, dict) else {}
    norm_perms = {
        "harness_mode": str(perms.get("harness_mode") or "by_rule"),
        "allowed_tools_or_cli_replacements": _dedup_list(perms.get("allowed_tools_or_cli_replacements")),
        "box_rule": str(perms.get("box_rule") or ""),
    }

    life = lifecycle_contract if isinstance(lifecycle_contract, dict) else {}
    norm_life = {
        "compaction_survivors": _dedup_list(life.get("compaction_survivors")),
        "wake_delivery_rules": _dedup_list(life.get("wake_delivery_rules")),
    }

    envelope: dict[str, Any] = {
        "envelope_version": ENVELOPE_VERSION,
        "role_identity": role_identity,
        "org_policy_pointers": org_policy_pointers,
        "checkpoint_ref": norm_checkpoint,
        "memory_knowledge_refs": _dedup_list(memory_knowledge_refs),
        "task_approval_state": norm_task,
        "tool_permission_contract": norm_perms,
        "lifecycle_contract": norm_life,
        "lessons_top20": str(lessons_top20 or "")[:LESSONS_MAX_CHARS],
    }
    if optional_extensions:
        envelope["optional_extensions"] = {str(k): v for k, v in sorted(optional_extensions.items())}
    return envelope


class BaseMockAdapter:
    """Reference carrier adapter declaring capabilities, limits, and fail-closed checks."""

    harness: str = ""
    adapter_version: str = "1.0"
    carrier_kind: str = ""
    max_bytes: int = 16384
    supports_hooks: bool = False
    supports_acp_permissions: bool = False
    compact_reinjects_hook: bool = False
    user_rules_cap_bytes: int | None = None
    project_doc_max_bytes: int | None = None
    supported_optional_fields: frozenset[str] = frozenset()

    def capabilities(self) -> dict[str, Any]:
        return {
            "harness": self.harness,
            "adapter_version": self.adapter_version,
            "carrier_kind": self.carrier_kind,
            "max_bytes": self.max_bytes,
            "supports_hooks": self.supports_hooks,
            "supports_acp_permissions": self.supports_acp_permissions,
            "compact_reinjects_hook": self.compact_reinjects_hook,
            "user_rules_cap_bytes": self.user_rules_cap_bytes,
            "project_doc_max_bytes": self.project_doc_max_bytes,
        }

    def _validate_required(self, envelope: dict[str, Any]) -> None:
        if not isinstance(envelope, dict):
            raise ContextContractFailClosedError("missing_required_field", self.harness, "envelope")
        for field in REQUIRED_ENVELOPE_FIELDS:
            if field not in envelope or envelope[field] is None:
                raise ContextContractFailClosedError("missing_required_field", self.harness, field)
        if envelope["envelope_version"] != ENVELOPE_VERSION:
            raise ContextContractFailClosedError("missing_required_field", self.harness, "envelope_version")
        role_id = envelope["role_identity"]
        if not isinstance(role_id, dict) or not str(role_id.get("role_key") or "").strip():
            raise ContextContractFailClosedError("missing_required_field", self.harness, "role_identity.role_key")
        if not str(role_id.get("card_text") or "").strip():
            raise ContextContractFailClosedError("missing_required_field", self.harness, "role_identity.card_text")
        pointers = envelope["org_policy_pointers"]
        if not isinstance(pointers, dict) or not str(pointers.get("role_charter_path") or "").strip():
            raise ContextContractFailClosedError(
                "missing_required_field", self.harness, "org_policy_pointers.role_charter_path"
            )
        ckpt = envelope["checkpoint_ref"]
        if not isinstance(ckpt, dict) or "completed_card_ids_do_not_replay" not in ckpt:
            raise ContextContractFailClosedError(
                "missing_required_field", self.harness, "checkpoint_ref.completed_card_ids_do_not_replay"
            )
        tstate = envelope["task_approval_state"]
        if not isinstance(tstate, dict) or not str(tstate.get("state") or "").strip():
            raise ContextContractFailClosedError("missing_required_field", self.harness, "task_approval_state.state")
        perms = envelope["tool_permission_contract"]
        if not isinstance(perms, dict) or not str(perms.get("harness_mode") or "").strip():
            raise ContextContractFailClosedError(
                "missing_required_field", self.harness, "tool_permission_contract.harness_mode"
            )
        if not isinstance(envelope["lifecycle_contract"], dict):
            raise ContextContractFailClosedError("missing_required_field", self.harness, "lifecycle_contract")
        if not isinstance(envelope["memory_knowledge_refs"], list):
            raise ContextContractFailClosedError("missing_required_field", self.harness, "memory_knowledge_refs")
        if not isinstance(envelope["lessons_top20"], str):
            raise ContextContractFailClosedError("missing_required_field", self.harness, "lessons_top20")

    def _validate_capabilities(self, envelope: dict[str, Any], *, explicit_brief_mode: bool) -> None:
        perms = envelope["tool_permission_contract"]
        mode = str(perms.get("harness_mode") or "").strip().lower()
        if ("acp" in mode and not self.supports_acp_permissions) or (
            "hook" in mode and not self.supports_hooks
        ):
            raise ContextContractFailClosedError(
                "unsupported_required_capability", self.harness, f"harness_mode={mode}"
            )
        if isinstance(self, ExternalWebSurfaceMockAdapter) and not explicit_brief_mode:
            raise ContextContractFailClosedError(
                "unsupported_required_capability", self.harness, "explicit_brief_mode_required"
            )

    def render(self, envelope: dict[str, Any], *, explicit_brief_mode: bool = False) -> dict[str, Any]:
        self._validate_required(envelope)
        self._validate_capabilities(envelope, explicit_brief_mode=explicit_brief_mode)

        carried_optional: dict[str, Any] = {}
        unsupported_fields: list[str] = []
        opt_ext = envelope.get("optional_extensions")
        if isinstance(opt_ext, dict):
            for key in sorted(opt_ext.keys()):
                if key in self.supported_optional_fields:
                    carried_optional[key] = opt_ext[key]
                else:
                    unsupported_fields.append(f"unsupported_here:{key}")

        payload: dict[str, Any] = {
            "envelope_version": envelope["envelope_version"],
            "adapter_version": self.adapter_version,
            "harness": self.harness,
            "carrier_kind": self.carrier_kind,
            "role_identity": envelope["role_identity"],
            "org_policy_pointers": envelope["org_policy_pointers"],
            "checkpoint_ref": envelope["checkpoint_ref"],
            "memory_knowledge_refs": envelope["memory_knowledge_refs"],
            "task_approval_state": envelope["task_approval_state"],
            "tool_permission_contract": envelope["tool_permission_contract"],
            "lifecycle_contract": envelope["lifecycle_contract"],
            "lessons_top20": envelope["lessons_top20"],
        }
        if carried_optional:
            payload["carried_optional"] = carried_optional
        if unsupported_fields:
            payload["unsupported_fields"] = unsupported_fields

        serialized = canonical_json(payload)
        byte_len = len(serialized.encode("utf-8"))
        if byte_len > self.max_bytes:
            raise ContextContractFailClosedError(
                "carrier_size_exceeded", self.harness, f"{byte_len}>{self.max_bytes}"
            )

        included = sorted(payload.keys())
        return {
            "harness": self.harness,
            "adapter_version": self.adapter_version,
            "carrier_kind": self.carrier_kind,
            "serialized": serialized,
            "byte_length": byte_len,
            "sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
            "field_names_included": included,
            "unsupported_fields": sorted(unsupported_fields),
            "payload": payload,
        }


class ClaudeMockAdapter(BaseMockAdapter):
    harness = "claude"
    carrier_kind = "session_start_hook"
    max_bytes = 65536
    supports_hooks = True
    supports_acp_permissions = False
    compact_reinjects_hook = True
    supported_optional_fields = frozenset({"claude_mcp_servers"})


class CodexMockAdapter(BaseMockAdapter):
    harness = "codex"
    carrier_kind = "developer_instructions"
    max_bytes = 32768
    project_doc_max_bytes = 32768
    supports_hooks = True
    supports_acp_permissions = False
    compact_reinjects_hook = False
    supported_optional_fields = frozenset({"codex_mcp_servers"})


class AgyAcpMockAdapter(BaseMockAdapter):
    harness = "agy"
    carrier_kind = "acp_system_prompt_append"
    max_bytes = 16500
    user_rules_cap_bytes = 16500
    supports_hooks = False
    supports_acp_permissions = True
    compact_reinjects_hook = False
    supported_optional_fields = frozenset({"agy_cli_replacements"})


class ExternalWebSurfaceMockAdapter(BaseMockAdapter):
    harness = "external_web"
    carrier_kind = "explicit_brief_only"
    max_bytes = 16384
    supports_hooks = False
    supports_acp_permissions = False
    compact_reinjects_hook = False
    supported_optional_fields = frozenset()


def build_provenance_record(rendered: dict[str, Any], *, model: str) -> dict[str, Any]:
    """Build a zero-prose provenance row (counts, hash, byte length, field names only)."""
    payload = rendered["payload"]
    return {
        "envelope_version": str(payload["envelope_version"]),
        "adapter_version": str(rendered["adapter_version"]),
        "harness": str(rendered["harness"]),
        "model": str(model or "unknown"),
        "byte_length": int(rendered["byte_length"]),
        "sha256": str(rendered["sha256"]),
        "field_names_included": list(rendered["field_names_included"]),
    }
