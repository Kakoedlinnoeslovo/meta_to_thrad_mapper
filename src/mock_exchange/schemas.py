"""Pydantic schemas for the mock Thrad exchange.

Field shapes mirror the platform.thrad.ai campaign creation flow exactly:
- Campaign Basics (campaign_identity, products, company_info)
- Targeting (geographic, keyword, prompt-bidding, personas)
- Reference Creatives (sponsored_message / sponsored_prompt / sponsored_poll)
- Budget (CPC/CPM strategy, daily_budget, frequency, start_date, start_time)
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Annotated, Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator


# Limits observed from the platform.thrad.ai screenshots
KEYWORD_MAX = 100
PROMPT_BID_MAX = 30
PERSONA_MAX = 15

# Variant character limits — invented industry defaults; documented in the plan's Decision Log
HEADLINE_MAX = 60
LONG_HEADLINE_MAX = 90
DESCRIPTION_MAX = 200

ALLOWED_CTAS = (
    "Shop Now",
    "Learn More",
    "Get Started",
    "Try Free",
    "Sign Up",
    "Download",
)

CtaType = Literal["Shop Now", "Learn More", "Get Started", "Try Free", "Sign Up", "Download"]
AdFormat = Literal["sponsored_message", "sponsored_prompt", "sponsored_poll"]
BidStrategy = Literal["CPC", "CPM"]
Frequency = Literal["Daily", "Weekly", "Monthly"]


class Product(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=400)
    landing_url: HttpUrl
    sku: str | None = None


class CompanyInfo(BaseModel):
    brand_name: str = Field(min_length=1, max_length=120)
    brand_information: str = Field(
        min_length=10,
        max_length=2000,
        description="Brand vision, mission, voice, tone — anything the AI should understand.",
    )


class Targeting(BaseModel):
    countries: list[str] = Field(default_factory=list)
    positive_keywords: Annotated[list[str], Field(default_factory=list, max_length=KEYWORD_MAX)]
    negative_keywords: Annotated[list[str], Field(default_factory=list, max_length=KEYWORD_MAX)]
    positive_prompts: Annotated[list[str], Field(default_factory=list, max_length=PROMPT_BID_MAX)]
    negative_prompts: Annotated[list[str], Field(default_factory=list, max_length=PROMPT_BID_MAX)]
    personas: Annotated[list[str], Field(default_factory=list, max_length=PERSONA_MAX)]

    @model_validator(mode="after")
    def _at_least_one_signal(self) -> "Targeting":
        if not (self.positive_keywords or self.positive_prompts or self.personas):
            raise ValueError(
                "targeting needs at least one of: positive_keywords, positive_prompts, personas"
            )
        return self


class Variant(BaseModel):
    ad_format: AdFormat
    headline: str = Field(min_length=1, max_length=HEADLINE_MAX)
    long_headline: str | None = Field(default=None, max_length=LONG_HEADLINE_MAX)
    description: str = Field(min_length=1, max_length=DESCRIPTION_MAX)
    cta: CtaType | None = None
    product_id: str | None = None


class Budget(BaseModel):
    bid_strategy: BidStrategy
    cpc: float | None = Field(default=None, ge=0)
    cpm: float | None = Field(default=None, ge=0)
    daily_budget: float = Field(gt=0)
    frequency: Frequency = "Daily"
    start_date: date
    start_time: str = Field(pattern=r"^\d{2}:\d{2}$", description="HH:MM 24-hour")

    @field_validator("start_time")
    @classmethod
    def _valid_time(cls, v: str) -> str:
        time.fromisoformat(v)  # raises if invalid
        return v

    @model_validator(mode="after")
    def _strategy_consistency(self) -> "Budget":
        if self.bid_strategy == "CPC":
            if self.cpc is None or self.cpc <= 0:
                raise ValueError("bid_strategy=CPC requires a positive cpc value")
        else:  # CPM
            if self.cpm is None or self.cpm <= 0:
                raise ValueError("bid_strategy=CPM requires a positive cpm value")
        return self

    def start_datetime(self) -> datetime:
        h, m = self.start_time.split(":")
        return datetime.combine(self.start_date, time(int(h), int(m)))


class CampaignDraft(BaseModel):
    campaign_name: str = Field(min_length=1, max_length=120)
    products: list[Product] = Field(min_length=1)
    company_info: CompanyInfo
    targeting: Targeting
    reference_creatives: list[Variant] = Field(min_length=1)
    budget: Budget


class CampaignRecord(CampaignDraft):
    campaign_id: str
    status: Literal["draft", "pending_approval", "launched", "rejected"] = "draft"
    created_at: datetime


# ---------- Auction / launch wire shapes ----------


class IntentScoreRequest(BaseModel):
    prompt: str
    campaign_id: str | None = None
    variant: Variant | None = None
    campaign_context: dict | None = None


class IntentScoreResponse(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    rationale: str
    matched_terms: list[str] = Field(default_factory=list)


class BidRequest(BaseModel):
    campaign_id: str
    prompt: str
    max_cpc: float = Field(gt=0)


class BidResponse(BaseModel):
    win: bool
    cleared_price: float
    intent_score: float
    reason: str


class LaunchRequest(BaseModel):
    campaign_id: str


class Violation(BaseModel):
    code: str
    field: str | None = None
    message: str


class NeedsApprovalSummary(BaseModel):
    campaign_name: str
    brand_name: str
    top_variant: Variant
    cpc: float
    daily_budget: float
    start_date: date
    start_time: str
    wallet_balance: float
    expected_daily_reach: int


class LaunchResponse(BaseModel):
    status: Literal["needs_approval", "policy_violation"]
    token: str | None = None
    summary: NeedsApprovalSummary | None = None
    violations: list[Violation] = Field(default_factory=list)


class ConfirmRequest(BaseModel):
    token: str


class ConfirmResponse(BaseModel):
    status: Literal["launched", "expired", "unknown_token", "already_used"]
    campaign_id: str | None = None
    launched_at: datetime | None = None
    detail: str | None = None


class BudgetSnapshot(BaseModel):
    campaign_id: str
    wallet_balance: float
    reserved: float
    spent: float
