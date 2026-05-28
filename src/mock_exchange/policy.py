"""Hard-policy enforcement for /launch.

Each check returns a Violation or None. The agent cannot reason its way around these —
they live in the exchange, not the prompt.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .schemas import Budget, CampaignDraft, Violation


CPC_MIN = 0.50
CPC_MAX = 10.00
START_WINDOW_HOURS = 48


def check_cpc_range(budget: Budget) -> Violation | None:
    if budget.bid_strategy != "CPC":
        return None  # CPM not in the policy table; allow through (out of scope)
    cpc = budget.cpc or 0
    if cpc < CPC_MIN or cpc > CPC_MAX:
        return Violation(
            code="cpc_out_of_range",
            field="budget.cpc",
            message=f"cpc={cpc:.2f} is outside allowed range [${CPC_MIN:.2f}, ${CPC_MAX:.2f}]",
        )
    return None


def check_start_window(
    budget: Budget,
    *,
    now: datetime | None = None,
) -> Violation | None:
    now = now or datetime.now()
    earliest = now + timedelta(hours=START_WINDOW_HOURS)
    start_dt = budget.start_datetime()
    if start_dt < earliest:
        delta_h = (earliest - start_dt).total_seconds() / 3600
        return Violation(
            code="start_window_too_soon",
            field="budget.start_date",
            message=(
                f"start_datetime={start_dt.isoformat()} is "
                f"{delta_h:.1f}h short of the {START_WINDOW_HOURS}h minimum lead time"
            ),
        )
    return None


def check_budget_against_wallet(
    budget: Budget,
    wallet_balance: float,
) -> Violation | None:
    if wallet_balance <= 0:
        return Violation(
            code="wallet_empty",
            field="wallet",
            message=f"wallet_balance=${wallet_balance:.2f}; cannot fund any campaign",
        )
    if budget.daily_budget > wallet_balance:
        return Violation(
            code="daily_budget_exceeds_wallet",
            field="budget.daily_budget",
            message=(
                f"daily_budget=${budget.daily_budget:.2f} exceeds wallet_balance=${wallet_balance:.2f}"
            ),
        )
    return None


def evaluate_launch(
    draft: CampaignDraft,
    wallet_balance: float,
    *,
    now: datetime | None = None,
) -> list[Violation]:
    """Run all hard-policy checks; return list of violations (empty list = pass)."""
    out: list[Violation] = []
    for fn, args in (
        (check_cpc_range, (draft.budget,)),
        (check_start_window, (draft.budget,)),
        (check_budget_against_wallet, (draft.budget, wallet_balance)),
    ):
        # Custom dispatch because check_start_window takes a kwarg
        if fn is check_start_window:
            v = fn(draft.budget, now=now)  # type: ignore[arg-type]
        else:
            v = fn(*args)
        if v is not None:
            out.append(v)
    return out
