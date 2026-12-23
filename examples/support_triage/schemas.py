"""Structured schemas for the Customer Support Triage Agent workflow."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TicketCategory = Literal[
    "account_access",
    "technical_issue",
    "billing_question",
    "general_inquiry",
    "escalation_required",
]


class SupportTicket(BaseModel):
    """Fictional synthetic support ticket."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ticket_id: str = Field(min_length=1)
    customer_name: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)


class DraftSupportResponse(BaseModel):
    """Validated structured triage classification and proposed reply."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ticket_id: str = Field(min_length=1)
    category: TicketCategory
    policy_id: str = Field(min_length=1)
    proposed_reply: str = Field(min_length=1)
    escalate: bool = False
    source: Literal["scripted_fixture_triage", "live_model_triage"]
