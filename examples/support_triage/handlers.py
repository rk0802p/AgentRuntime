"""Trusted handlers, simulated persistent outbox, and policy for Support Triage Agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from examples.support_triage.schemas import DraftSupportResponse, SupportTicket
from pydantic import ValidationError

from agentruntime.exceptions import WorkflowValidationError
from agentruntime.models.tool import SideEffectCategory
from agentruntime.providers.mock import (
    MockModelProvider,
    mock_final_response,
    mock_tool_calls_response,
)
from agentruntime.security.policies import PolicyDecision, PolicyRule, SecurityPolicy
from agentruntime.tools.registry import FunctionRegistry, ToolRegistry

DEFAULT_POLICIES_PATH = Path(__file__).parent / "fixtures" / "policies.json"
DEFAULT_TICKETS_PATH = Path(__file__).parent / "fixtures" / "tickets.json"


class SimulatedOutbox:
    """Independent persistent JSONL fixture store simulating external message sends."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def send(
        self,
        *,
        ticket_id: str,
        message: str,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        existing = self.records()
        if idempotency_key is not None:
            for rec in existing:
                if rec.get("idempotency_key") == idempotency_key:
                    return {
                        "sent": True,
                        "deduplicated": True,
                        "message_id": rec["message_id"],
                        "ticket_id": rec["ticket_id"],
                    }
        msg_id = f"sim-msg-{len(existing) + 1:04d}"
        entry = {
            "message_id": msg_id,
            "ticket_id": ticket_id,
            "message": message,
            "idempotency_key": idempotency_key,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
        return {
            "sent": True,
            "deduplicated": False,
            "message_id": msg_id,
            "ticket_id": ticket_id,
        }

    def records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = [
            line for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()
        ]
        return [json.loads(line) for line in lines]

    def count(self) -> int:
        return len(self.records())


def build_security_policy() -> SecurityPolicy:
    """Least-privilege policy: allow validation/lookup, require approval for simulated send."""
    return SecurityPolicy(
        policy_id="support-triage-least-privilege",
        version="1.0.0",
        rules=(
            PolicyRule(
                id="allow-safe-triage-ops",
                handler_names=(
                    "ticket.validate",
                    "policy.lookup",
                    "response.validate",
                    "outcome.record",
                ),
                effect=PolicyDecision.ALLOW,
            ),
            PolicyRule(
                id="approve-simulated-send",
                handler_names=("support.send_simulated",),
                effect=PolicyDecision.REQUIRE_APPROVAL,
            ),
        ),
    )


def build_registries(
    *,
    outbox: SimulatedOutbox,
    policies_path: Path = DEFAULT_POLICIES_PATH,
    idempotent_send: bool = True,
    invocation_counter: dict[str, int] | None = None,
) -> tuple[FunctionRegistry, ToolRegistry]:
    """Build function and tool registries for Support Triage Agent."""
    policies: dict[str, Any] = json.loads(policies_path.read_text(encoding="utf-8"))
    counts = invocation_counter if invocation_counter is not None else {}

    def _bump(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1

    def validate_ticket(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("ticket.validate")
        try:
            ticket = SupportTicket.model_validate(inp.get("ticket", inp))
        except ValidationError as exc:
            raise WorkflowValidationError(
                f"Invalid support ticket: {exc}",
                code="INVALID_SUPPORT_TICKET",
            ) from exc
        return {"ticket": ticket.model_dump(mode="json"), "ticket_id": ticket.ticket_id}

    def policy_lookup(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("policy.lookup")
        category = str(inp["category"])
        policy = policies.get(category)
        if policy is None:
            return {"found": False, "category": category, "policy": None}
        return {"found": True, "category": category, "policy": policy}

    def validate_response(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("response.validate")
        raw_draft = (
            inp["draft"]
            if "draft" in inp
            else {
                "ticket_id": inp.get("ticket_id"),
                "category": inp.get("category"),
                "policy_id": inp.get("policy_id"),
                "proposed_reply": inp.get("proposed_reply"),
                "escalate": inp.get("escalate", False),
                "source": inp.get("source"),
            }
        )
        try:
            draft = DraftSupportResponse.model_validate(raw_draft)
        except ValidationError as exc:
            raise WorkflowValidationError(
                f"Invalid draft support response: {exc}",
                code="INVALID_DRAFT_RESPONSE",
            ) from exc
        return {
            "draft": draft.model_dump(mode="json"),
            "ticket_id": draft.ticket_id,
            "proposed_reply": draft.proposed_reply,
            "category": draft.category,
        }

    def send_simulated(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("support.send_simulated")
        key = str(inp["idempotency_key"]) if "idempotency_key" in inp else None
        return outbox.send(
            ticket_id=str(inp["ticket_id"]),
            message=str(inp["proposed_reply"]),
            idempotency_key=key if idempotent_send else None,
        )

    def record_outcome(inp: dict[str, Any]) -> dict[str, Any]:
        _bump("outcome.record")
        return {
            "ticket_id": str(inp["ticket_id"]),
            "message_id": str(inp["message_id"]),
            "deduplicated": bool(inp.get("deduplicated", False)),
            "status": "recorded",
        }

    fn_reg = FunctionRegistry()
    fn_reg.register("ticket.validate", validate_ticket, side_effect=SideEffectCategory.PURE)
    fn_reg.register("response.validate", validate_response, side_effect=SideEffectCategory.PURE)
    fn_reg.register("outcome.record", record_outcome, side_effect=SideEffectCategory.PURE)

    tool_reg = ToolRegistry()
    tool_reg.register(
        "policy.lookup",
        policy_lookup,
        side_effect=SideEffectCategory.READ_ONLY,
        description="Look up a synthetic support policy by ticket category.",
    )
    tool_reg.register(
        "support.send_simulated",
        send_simulated,
        side_effect=(
            SideEffectCategory.IDEMPOTENT if idempotent_send else SideEffectCategory.NON_IDEMPOTENT
        ),
        description="Append a simulated customer reply to an isolated persistent JSONL outbox.",
    )
    return fn_reg, tool_reg


def build_scripted_triage_provider(
    *,
    ticket_id: str = "T-1001",
    category: str = "account_access",
    policy_id: str = "POL-ACC-001",
    proposed_reply: str = "Please use the self-service password reset link; never share passwords.",
) -> MockModelProvider:
    """Offline deterministic triage provider."""
    return MockModelProvider(
        [
            mock_tool_calls_response([("lookup-1", "policy.lookup", {"category": category})]),
            mock_final_response(
                structured_output={
                    "ticket_id": ticket_id,
                    "category": category,
                    "policy_id": policy_id,
                    "proposed_reply": proposed_reply,
                    "escalate": category == "escalation_required",
                    "source": "scripted_fixture_triage",
                }
            ),
        ],
        name="mock-triage",
    )
