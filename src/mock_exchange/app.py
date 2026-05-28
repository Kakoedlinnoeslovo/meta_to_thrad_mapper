"""FastAPI app — mock Thrad exchange.

Endpoints (all JSON):
  POST /campaigns          → CampaignRecord
  POST /intent_score       → IntentScoreResponse
  POST /bid                → BidResponse
  POST /launch             → LaunchResponse (needs_approval | policy_violation)
  POST /confirm            → ConfirmResponse
  GET  /budget/{id}        → BudgetSnapshot
  GET  /healthz            → {status: "ok"}
  POST /admin/reset        → reset in-memory store (demo helper)
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from .policy import evaluate_launch
from .schemas import (
    BidRequest,
    BidResponse,
    BudgetSnapshot,
    CampaignDraft,
    CampaignRecord,
    ConfirmRequest,
    ConfirmResponse,
    IntentScoreRequest,
    IntentScoreResponse,
    LaunchRequest,
    LaunchResponse,
    NeedsApprovalSummary,
    Variant,
)
from .store import ApprovalToken, get_store, reset_store


app = FastAPI(
    title="Mock Thrad Exchange",
    version="0.1.0",
    description="Local mock of the Thrad ad exchange for the Meta-to-Thrad agent demo.",
)


# ---------- helpers ----------


def _expected_daily_reach(daily_budget: float, cpc: float | None) -> int:
    if not cpc or cpc <= 0:
        return 0
    return int(daily_budget // cpc)


def _intent_score_for(prompt: str, *, positive_prompts: list[str], negative_prompts: list[str]) -> tuple[float, list[str]]:
    """Cheap deterministic keyword-overlap score on positive_prompts, with a penalty for negative_prompts.

    Heuristic: tokenize, count overlaps with each positive_prompt, score = best_overlap / max_tokens.
    Cap to [0, 1]. Apply negative penalty: subtract 0.4 if any negative_prompt token matches.
    Demo-stable (deterministic), explainable (rationale is the matched terms).
    """
    p_tokens = _tokens(prompt)
    if not p_tokens:
        return 0.0, []

    best_score = 0.0
    best_match: list[str] = []
    for pp in positive_prompts:
        pp_tokens = _tokens(pp)
        if not pp_tokens:
            continue
        common = sorted(set(p_tokens) & set(pp_tokens))
        if not common:
            continue
        # Normalize against the smaller of the two — generous to short campaign prompts.
        score = len(common) / max(2, min(len(pp_tokens), len(p_tokens)))
        score = min(1.0, score)
        if score > best_score:
            best_score = score
            best_match = common

    # Negative penalty
    for np_p in negative_prompts:
        if set(_tokens(np_p)) & set(p_tokens):
            best_score = max(0.0, best_score - 0.4)
            break

    return round(best_score, 3), best_match


def _tokens(text: str) -> list[str]:
    return [t.strip(".,!?;:'\"()[]") for t in text.lower().split() if len(t) > 3]


def _campaign_or_404(campaign_id: str) -> CampaignRecord:
    record = get_store().get_campaign(campaign_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"campaign {campaign_id} not found")
    return record


# ---------- endpoints ----------


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    s = get_store()
    return {
        "status": "ok",
        "wallet_balance": s.wallet_balance,
        "campaigns": len(s.campaigns),
        "now": datetime.now().isoformat(),
    }


@app.post("/admin/reset")
def admin_reset() -> dict[str, Any]:
    s = reset_store()
    return {"status": "reset", "wallet_balance": s.wallet_balance}


@app.post("/campaigns", response_model=CampaignRecord)
def create_campaign(draft: CampaignDraft) -> CampaignRecord:
    return get_store().create_campaign(draft)


@app.post("/intent_score", response_model=IntentScoreResponse)
def intent_score(req: IntentScoreRequest) -> IntentScoreResponse:
    """Score a prompt against either a stored campaign OR an inline variant proposal.

    The agent uses the inline-variant path (with campaign_context) BEFORE persisting,
    to rank variants and pick the top 2-3.
    """
    s = get_store()
    positive_prompts: list[str] = []
    negative_prompts: list[str] = []
    headline_descriptor = ""

    if req.campaign_id:
        record = s.get_campaign(req.campaign_id)
        if record is None:
            raise HTTPException(status_code=404, detail="campaign not found")
        positive_prompts = list(record.targeting.positive_prompts)
        negative_prompts = list(record.targeting.negative_prompts)
        if record.reference_creatives:
            headline_descriptor = record.reference_creatives[0].headline
    elif req.variant is not None:
        # Inline mode: score the variant text itself against the prompt as a stand-in.
        positive_prompts = [
            f"{req.variant.headline} {req.variant.description}",
        ]
        ctx = req.campaign_context or {}
        if ctx.get("positive_prompts"):
            positive_prompts.extend(ctx["positive_prompts"])
        if ctx.get("negative_prompts"):
            negative_prompts.extend(ctx["negative_prompts"])
        headline_descriptor = req.variant.headline
    else:
        raise HTTPException(
            status_code=400,
            detail="provide either campaign_id or variant",
        )

    score, matched = _intent_score_for(
        req.prompt,
        positive_prompts=positive_prompts,
        negative_prompts=negative_prompts,
    )

    if score == 0:
        rationale = (
            f"No keyword overlap between user prompt and campaign signals. "
            f"Headline: {headline_descriptor!r}"
        )
    elif score < 0.4:
        rationale = (
            f"Weak overlap ({matched}). Variant unlikely to win an auction at this prompt."
        )
    else:
        rationale = f"Strong contextual match on terms: {matched}"

    return IntentScoreResponse(score=score, rationale=rationale, matched_terms=matched)


@app.post("/bid", response_model=BidResponse)
def submit_bid(req: BidRequest) -> BidResponse:
    record = _campaign_or_404(req.campaign_id)
    score, matched = _intent_score_for(
        req.prompt,
        positive_prompts=list(record.targeting.positive_prompts),
        negative_prompts=list(record.targeting.negative_prompts),
    )
    threshold = 0.4
    if score >= threshold:
        cleared = round(req.max_cpc * score, 2)
        return BidResponse(
            win=True,
            cleared_price=cleared,
            intent_score=score,
            reason=f"Won at intent_score={score} (matched {matched}); cleared at max_cpc * score",
        )
    return BidResponse(
        win=False,
        cleared_price=0.0,
        intent_score=score,
        reason=(
            f"Lost: intent_score={score} below threshold={threshold}. "
            f"Either expand positive_prompts or rewrite the variant for stronger relevance."
        ),
    )


@app.post("/launch", response_model=LaunchResponse)
def request_launch(req: LaunchRequest) -> LaunchResponse:
    s = get_store()
    record = _campaign_or_404(req.campaign_id)

    violations = evaluate_launch(record, wallet_balance=s.wallet_balance)
    if violations:
        return LaunchResponse(status="policy_violation", violations=violations)

    # Build the approval card summary.
    top_variant: Variant = record.reference_creatives[0]
    summary = NeedsApprovalSummary(
        campaign_name=record.campaign_name,
        brand_name=record.company_info.brand_name,
        top_variant=top_variant,
        cpc=record.budget.cpc or 0.0,
        daily_budget=record.budget.daily_budget,
        start_date=record.budget.start_date,
        start_time=record.budget.start_time,
        wallet_balance=s.wallet_balance,
        expected_daily_reach=_expected_daily_reach(record.budget.daily_budget, record.budget.cpc),
    )
    approval = s.issue_token(record.campaign_id, summary)
    return LaunchResponse(
        status="needs_approval",
        token=approval.token,
        summary=summary,
    )


@app.post("/confirm", response_model=ConfirmResponse)
def confirm_launch(req: ConfirmRequest) -> ConfirmResponse:
    s = get_store()
    result = s.consume_token(req.token)
    if isinstance(result, str):
        return ConfirmResponse(status=result, detail=f"token issue: {result}")  # type: ignore[arg-type]
    approval: ApprovalToken = result
    record = _campaign_or_404(approval.campaign_id)
    record.status = "launched"
    s.debit(record.budget.daily_budget, campaign_id=record.campaign_id, reason="day_1_reserve")
    return ConfirmResponse(
        status="launched",
        campaign_id=record.campaign_id,
        launched_at=datetime.now(),
        detail=f"Reserved ${record.budget.daily_budget:.2f} from wallet for day 1.",
    )


@app.get("/budget/{campaign_id}", response_model=BudgetSnapshot)
def budget_snapshot(campaign_id: str) -> BudgetSnapshot:
    s = get_store()
    record = _campaign_or_404(campaign_id)
    spent = sum(e["amount"] for e in s.spend_history if e["campaign_id"] == campaign_id)
    return BudgetSnapshot(
        campaign_id=campaign_id,
        wallet_balance=s.wallet_balance,
        reserved=s.reserved_for(campaign_id),
        spent=spent,
    )


# ---------- entrypoint ----------


def run() -> None:
    """Launched via `python -m mock_exchange.app` or the project script."""
    import uvicorn

    uvicorn.run(
        "mock_exchange.app:app",
        host="127.0.0.1",
        port=8001,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    run()
