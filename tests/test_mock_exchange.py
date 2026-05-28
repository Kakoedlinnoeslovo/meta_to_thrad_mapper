"""Phase 2 tests: schemas + policy.

Agent loop is intentionally not tested (low ROI under time pressure). These tests
cover the exchange's contract surface — that's where bugs would silently corrupt the demo.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from pydantic import ValidationError

from mock_exchange.policy import (
    CPC_MAX,
    CPC_MIN,
    START_WINDOW_HOURS,
    check_budget_against_wallet,
    check_cpc_range,
    check_start_window,
    evaluate_launch,
)
from mock_exchange.schemas import (
    Budget,
    CampaignDraft,
    CompanyInfo,
    Product,
    Targeting,
    Variant,
)


# ---------- helpers ----------


def _budget(
    *,
    cpc: float = 2.50,
    daily_budget: float = 100.0,
    days_ahead: int = 3,
    bid_strategy: str = "CPC",
) -> Budget:
    return Budget.model_validate(
        {
            "bid_strategy": bid_strategy,
            "cpc": cpc if bid_strategy == "CPC" else None,
            "cpm": 5.0 if bid_strategy == "CPM" else None,
            "daily_budget": daily_budget,
            "frequency": "Daily",
            "start_date": date.today() + timedelta(days=days_ahead),
            "start_time": "09:00",
        }
    )


def _draft(**budget_overrides) -> CampaignDraft:
    return CampaignDraft(
        campaign_name="Glam AI · test",
        products=[
            Product(
                name="Glam AI",
                description="AI photo studio for everyone",
                landing_url="https://glam.ai/",
            )
        ],
        company_info=CompanyInfo(
            brand_name="Glam AI",
            brand_information="AI photo studio that turns one selfie into pro portraits.",
        ),
        targeting=Targeting(
            positive_prompts=["help me look professional in a photo"],
            personas=["gen-z creators"],
        ),
        reference_creatives=[
            Variant(
                ad_format="sponsored_message",
                headline="Skip the studio",
                description="Drop a selfie, get pro portraits in seconds.",
                cta="Try Free",
            )
        ],
        budget=_budget(**budget_overrides),
    )


# ---------- schema validation ----------


def test_variant_headline_max_60():
    with pytest.raises(ValidationError):
        Variant(
            ad_format="sponsored_message",
            headline="x" * 61,
            description="ok",
        )


def test_variant_description_max_200():
    with pytest.raises(ValidationError):
        Variant(
            ad_format="sponsored_message",
            headline="ok",
            description="y" * 201,
        )


def test_targeting_requires_at_least_one_signal():
    with pytest.raises(ValidationError) as exc:
        Targeting()
    assert "at least one" in str(exc.value)


def test_targeting_keyword_cap_100():
    with pytest.raises(ValidationError):
        Targeting(positive_keywords=[f"k{i}" for i in range(101)])


def test_targeting_personas_cap_15():
    with pytest.raises(ValidationError):
        Targeting(
            positive_prompts=["x"],
            personas=[f"p{i}" for i in range(16)],
        )


def test_budget_cpc_requires_value():
    with pytest.raises(ValidationError):
        Budget.model_validate(
            {
                "bid_strategy": "CPC",
                "cpc": None,
                "daily_budget": 100,
                "start_date": date.today() + timedelta(days=3),
                "start_time": "09:00",
            }
        )


def test_budget_invalid_time_format():
    with pytest.raises(ValidationError):
        Budget.model_validate(
            {
                "bid_strategy": "CPC",
                "cpc": 2,
                "daily_budget": 100,
                "start_date": date.today() + timedelta(days=3),
                "start_time": "9:00",  # missing leading zero
            }
        )


# ---------- policy: CPC range ----------


def test_cpc_in_range_passes():
    assert check_cpc_range(_budget(cpc=2.50)) is None


def test_cpc_below_min_fails():
    v = check_cpc_range(_budget(cpc=CPC_MIN - 0.01))
    assert v is not None and v.code == "cpc_out_of_range"


def test_cpc_above_max_fails():
    v = check_cpc_range(_budget(cpc=CPC_MAX + 0.01))
    assert v is not None and v.code == "cpc_out_of_range"


def test_cpm_strategy_skips_cpc_check():
    assert check_cpc_range(_budget(bid_strategy="CPM")) is None


# ---------- policy: start window ----------


def test_start_window_three_days_passes():
    assert check_start_window(_budget(days_ahead=3)) is None


def test_start_window_twelve_hours_fails():
    fixed_now = datetime.now()
    b = _budget(days_ahead=0)
    # Override to 12h ahead
    b = Budget.model_validate(
        {
            "bid_strategy": "CPC",
            "cpc": 2,
            "daily_budget": 100,
            "start_date": (fixed_now + timedelta(hours=12)).date(),
            "start_time": (fixed_now + timedelta(hours=12)).strftime("%H:%M"),
        }
    )
    v = check_start_window(b, now=fixed_now)
    assert v is not None and v.code == "start_window_too_soon"


def test_start_window_exactly_48h_passes():
    fixed_now = datetime(2026, 6, 1, 9, 0, 0)
    b = Budget.model_validate(
        {
            "bid_strategy": "CPC",
            "cpc": 2,
            "daily_budget": 100,
            "start_date": (fixed_now + timedelta(hours=START_WINDOW_HOURS)).date(),
            "start_time": (fixed_now + timedelta(hours=START_WINDOW_HOURS)).strftime("%H:%M"),
        }
    )
    assert check_start_window(b, now=fixed_now) is None


# ---------- policy: wallet ----------


def test_wallet_zero_fails():
    v = check_budget_against_wallet(_budget(daily_budget=10), 0)
    assert v is not None and v.code == "wallet_empty"


def test_daily_budget_exceeds_wallet_fails():
    v = check_budget_against_wallet(_budget(daily_budget=5000), 2000)
    assert v is not None and v.code == "daily_budget_exceeds_wallet"


def test_daily_budget_within_wallet_passes():
    assert check_budget_against_wallet(_budget(daily_budget=100), 2000) is None


# ---------- evaluate_launch composite ----------


def test_evaluate_launch_happy_path():
    draft = _draft()
    assert evaluate_launch(draft, wallet_balance=2000) == []


def test_evaluate_launch_collects_multiple_violations():
    fixed_now = datetime(2026, 6, 1, 9, 0, 0)
    draft = _draft(cpc=15.0, daily_budget=5000, days_ahead=0)
    violations = evaluate_launch(draft, wallet_balance=2000, now=fixed_now)
    codes = {v.code for v in violations}
    assert "cpc_out_of_range" in codes
    assert "start_window_too_soon" in codes
    assert "daily_budget_exceeds_wallet" in codes
