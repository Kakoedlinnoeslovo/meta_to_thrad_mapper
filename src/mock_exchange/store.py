"""In-memory state for the mock Thrad exchange.

Resets per process start. Single global instance; not threadsafe (single-worker uvicorn assumed).
"""

from __future__ import annotations

import secrets
import string
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .schemas import CampaignDraft, CampaignRecord, NeedsApprovalSummary


WALLET_SEED = 2_000.00
TOKEN_TTL = timedelta(minutes=5)


@dataclass
class ApprovalToken:
    token: str
    campaign_id: str
    summary: NeedsApprovalSummary
    expires_at: datetime
    used: bool = False


@dataclass
class Store:
    campaigns: dict[str, CampaignRecord] = field(default_factory=dict)
    wallet_balance: float = WALLET_SEED
    approval_tokens: dict[str, ApprovalToken] = field(default_factory=dict)
    spend_history: list[dict[str, Any]] = field(default_factory=list)

    # ---------- campaigns ----------

    def create_campaign(self, draft: CampaignDraft) -> CampaignRecord:
        campaign_id = "camp_" + _short_id()
        record = CampaignRecord(
            campaign_id=campaign_id,
            status="draft",
            created_at=datetime.now(),
            **draft.model_dump(),
        )
        self.campaigns[campaign_id] = record
        return record

    def get_campaign(self, campaign_id: str) -> CampaignRecord | None:
        return self.campaigns.get(campaign_id)

    # ---------- approval tokens ----------

    def issue_token(self, campaign_id: str, summary: NeedsApprovalSummary) -> ApprovalToken:
        token = "tok_" + _short_id(24)
        approval = ApprovalToken(
            token=token,
            campaign_id=campaign_id,
            summary=summary,
            expires_at=datetime.now() + TOKEN_TTL,
        )
        self.approval_tokens[token] = approval
        # Mark campaign as pending approval.
        campaign = self.campaigns.get(campaign_id)
        if campaign is not None:
            campaign.status = "pending_approval"
        return approval

    def consume_token(self, token: str) -> ApprovalToken | str:
        approval = self.approval_tokens.get(token)
        if approval is None:
            return "unknown_token"
        if approval.used:
            return "already_used"
        if datetime.now() > approval.expires_at:
            return "expired"
        approval.used = True
        return approval

    # ---------- wallet ----------

    def debit(self, amount: float, *, campaign_id: str, reason: str) -> None:
        self.wallet_balance -= amount
        self.spend_history.append(
            {
                "campaign_id": campaign_id,
                "amount": amount,
                "reason": reason,
                "at": datetime.now().isoformat(),
            }
        )

    def reserved_for(self, campaign_id: str) -> float:
        # Simple model: reserve 1 day of daily_budget when launched.
        c = self.campaigns.get(campaign_id)
        if c is None or c.status != "launched":
            return 0.0
        return float(c.budget.daily_budget)


_STORE: Store | None = None


def get_store() -> Store:
    global _STORE
    if _STORE is None:
        _STORE = Store()
    return _STORE


def reset_store() -> Store:
    """Test/demo helper: forcibly re-initialize state."""
    global _STORE
    _STORE = Store()
    return _STORE


def _short_id(n: int = 12) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))
