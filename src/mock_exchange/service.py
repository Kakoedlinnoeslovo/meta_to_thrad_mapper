"""In-process Thrad exchange service.

Replaces the FastAPI/uvicorn server with direct Python calls. Same semantics, no
HTTP, no port, no boot. The agent's ExchangeClient calls these functions
directly.

State lives in the singleton `store.py`; policy is enforced by `policy.py`;
schemas come from `schemas.py`. This module is the thin glue.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from .policy import evaluate_launch
from .schemas import CampaignDraft, NeedsApprovalSummary
from .store import ApprovalToken, get_store


# ---------- intent scoring (deterministic keyword-overlap heuristic) ----------


_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> set[str]:
    """Lowercase tokens of length >= 3. Tiny set keeps the score stable per demo run."""
    return {t for t in _TOKEN_RE.findall(text.lower()) if len(t) >= 3}


def intent_score(
    prompt: str,
    campaign_id: str | None = None,
    variant: dict[str, Any] | None = None,
    campaign_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score a chat prompt against either a persisted campaign's targeting or an
    in-flight variant + campaign context.

    Heuristic: collect "target tokens" from the campaign's positive_prompts +
    keywords (or the variant's copy + brand context), intersect with prompt
    tokens, then score = base + 0.1 * matched_count, capped at 1.0. Demo-stable
    by construction.
    """
    p_tokens = _tokenize(prompt)
    target_terms: set[str] = set()

    if campaign_id:
        store = get_store()
        c = store.get_campaign(campaign_id)
        if c is None:
            return {
                "error": "campaign_not_found",
                "campaign_id": campaign_id,
                "score": 0.0,
                "rationale": f"unknown campaign_id={campaign_id}",
                "matched_terms": [],
            }
        for pp in c.targeting.positive_prompts:
            target_terms |= _tokenize(pp)
        for kw in c.targeting.positive_keywords:
            target_terms |= _tokenize(kw)
        target_terms |= _tokenize(c.company_info.brand_name)

    if variant:
        for field in ("headline", "long_headline", "description"):
            value = variant.get(field)
            if isinstance(value, str):
                target_terms |= _tokenize(value)

    if campaign_context:
        for key in ("brand_name", "brand_information"):
            value = campaign_context.get(key)
            if isinstance(value, str):
                target_terms |= _tokenize(value)
        for product in campaign_context.get("products") or []:
            if isinstance(product, dict):
                target_terms |= _tokenize(str(product.get("name") or ""))
                target_terms |= _tokenize(str(product.get("description") or ""))

    matched = sorted(p_tokens & target_terms)
    if not target_terms or not p_tokens:
        score = 0.0
    elif not matched:
        score = 0.0
    else:
        # Base of 0.4 means single-overlap prompts still win demo bids; ramp up from there.
        score = min(0.4 + 0.1 * len(matched), 1.0)

    return {
        "score": round(score, 3),
        "rationale": f"matched {len(matched)} of {len(p_tokens)} prompt tokens against target vocabulary",
        "matched_terms": matched[:10],
    }


# ---------- campaigns ----------


def create_campaign(draft: dict[str, Any]) -> dict[str, Any]:
    """Validate against the Pydantic schema and persist. Surface field-level
    validation errors so the agent can fix and retry."""
    try:
        validated = CampaignDraft.model_validate(draft)
    except ValidationError as e:
        return {
            "error": "validation_error",
            "validation_errors": [
                {
                    "loc": ".".join(str(p) for p in err["loc"]),
                    "type": err["type"],
                    "msg": err["msg"],
                }
                for err in e.errors()
            ],
        }
    store = get_store()
    record = store.create_campaign(validated)
    return {
        "campaign_id": record.campaign_id,
        "status": record.status,
        "created_at": record.created_at.isoformat(),
    }


# ---------- bidding ----------


def submit_bid(campaign_id: str, prompt: str, max_cpc: float) -> dict[str, Any]:
    """Score the prompt against the campaign and decide auction outcome."""
    score_result = intent_score(prompt, campaign_id=campaign_id)
    if "error" in score_result:
        return {
            "win": False,
            "cleared_price": 0.0,
            "intent_score": 0.0,
            "reason": score_result["error"],
        }
    score = score_result["score"]
    if score >= 0.4:
        cleared = round(max_cpc * score, 2)
        return {
            "win": True,
            "cleared_price": cleared,
            "intent_score": score,
            "reason": f"score={score} >= 0.4 threshold; cleared at max_cpc * score",
        }
    return {
        "win": False,
        "cleared_price": 0.0,
        "intent_score": score,
        "reason": f"score={score} below 0.4 threshold",
    }


# ---------- launch (two-phase via approval token) ----------


def request_launch(campaign_id: str) -> dict[str, Any]:
    """Run hard-policy checks. Either issue an approval token (CLI will pause)
    or surface every violation so the agent can refuse in its own voice."""
    store = get_store()
    c = store.get_campaign(campaign_id)
    if c is None:
        return {
            "status": "policy_violation",
            "violations": [
                {
                    "code": "campaign_not_found",
                    "field": "campaign_id",
                    "message": f"unknown campaign_id={campaign_id}",
                }
            ],
        }

    # Reconstruct a CampaignDraft from the persisted record so policy can introspect it.
    draft = CampaignDraft(
        campaign_name=c.campaign_name,
        products=c.products,
        company_info=c.company_info,
        targeting=c.targeting,
        reference_creatives=c.reference_creatives,
        budget=c.budget,
    )
    violations = evaluate_launch(draft, store.wallet_balance)
    if violations:
        return {
            "status": "policy_violation",
            "violations": [v.model_dump() for v in violations],
        }

    top = c.reference_creatives[0]
    cpc = c.budget.cpc or 0.0
    summary = NeedsApprovalSummary(
        campaign_name=c.campaign_name,
        brand_name=c.company_info.brand_name,
        top_variant=top,
        cpc=cpc,
        daily_budget=c.budget.daily_budget,
        start_date=c.budget.start_date,
        start_time=c.budget.start_time,
        wallet_balance=store.wallet_balance,
        expected_daily_reach=int(c.budget.daily_budget / max(cpc, 0.01)),
    )
    approval = store.issue_token(campaign_id, summary)
    return {
        "status": "needs_approval",
        "token": approval.token,
        "summary": summary.model_dump(mode="json"),
    }


def confirm_launch(token: str) -> dict[str, Any]:
    """Consume the approval token and finalize the launch."""
    store = get_store()
    result: ApprovalToken | str = store.consume_token(token)
    if isinstance(result, str):
        return {"status": result, "detail": f"token state: {result}"}

    c = store.get_campaign(result.campaign_id)
    if c is None:
        return {"status": "unknown_token", "detail": "campaign disappeared between issue and confirm"}
    c.status = "launched"
    store.debit(
        c.budget.daily_budget,
        campaign_id=c.campaign_id,
        reason="initial_reservation",
    )
    return {
        "status": "launched",
        "campaign_id": c.campaign_id,
        "launched_at": datetime.now().isoformat(),
        "detail": f"reserved ${c.budget.daily_budget:.2f} from wallet (remaining ${store.wallet_balance:.2f})",
    }


# ---------- budget snapshot ----------


def get_budget(campaign_id: str) -> dict[str, Any]:
    """Wallet/reservation snapshot scoped to a campaign."""
    store = get_store()
    spent = sum(
        entry["amount"]
        for entry in store.spend_history
        if entry["campaign_id"] == campaign_id
    )
    return {
        "campaign_id": campaign_id,
        "wallet_balance": round(store.wallet_balance, 2),
        "reserved": round(store.reserved_for(campaign_id), 2),
        "spent": round(spent, 2),
    }
