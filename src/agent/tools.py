"""Tool schemas (for Anthropic) and dispatchers (Python implementations).

Tools are added incrementally across phases:
- Phase 1: fetch_meta_ad (fixtures-only)
- Phase 3a: check_landing_page (Tavily) + fetch_meta_ad (Tavily live, fallback to fixtures)
- Phase 3b: validate_variants, score_variants, create_campaign, submit_bid
- Phase 4:  request_launch, confirm_launch (two-phase via CLI pause)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

import httpx

from .exchange_client import ExchangeClient

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"

# ---------- Tool schemas (sent to Claude) ----------

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "fetch_meta_ad",
        "description": (
            "Fetch a Meta ad by URL or fixture id. Tries Tavily on real Meta Ad Library URLs; "
            "transparently falls back to local fixtures (glam_ai_ad_1, glam_ai_ad_2, glam_ai_ad_3) "
            "if no URL is provided or the live fetch fails. Returns the source creative the agent should recast."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "A Meta Ad Library URL. Optional — omit to load a fixture by id.",
                },
                "fixture_id": {
                    "type": "string",
                    "description": (
                        "Fixture id when url is omitted or fetch fails. "
                        "One of: glam_ai_ad_1, glam_ai_ad_2, glam_ai_ad_3."
                    ),
                },
            },
        },
    },
    {
        "name": "check_landing_page",
        "description": (
            "Fetch a landing page and verify whether a specific claim is supported by the page content. "
            "Use BEFORE finalizing variants whose headline makes a factual claim. "
            "Returns supported (bool), evidence snippet, and a verdict explanation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Landing page URL"},
                "claim": {
                    "type": "string",
                    "description": "The exact claim from your proposed headline or description, e.g. 'free trial available'.",
                },
            },
            "required": ["url", "claim"],
        },
    },
    {
        "name": "validate_variants",
        "description": (
            "Enforce Thrad's character limits and format on candidate Sponsored Message variants. "
            "Returns {accepted: [...], errors: [...]}. Iterate until errors is empty."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "variants": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ad_format": {
                                "type": "string",
                                "enum": ["sponsored_message", "sponsored_prompt", "sponsored_poll"],
                            },
                            "headline": {"type": "string"},
                            "long_headline": {"type": "string"},
                            "description": {"type": "string"},
                            "cta": {
                                "type": "string",
                                "enum": [
                                    "Shop Now",
                                    "Learn More",
                                    "Get Started",
                                    "Try Free",
                                    "Sign Up",
                                    "Download",
                                ],
                            },
                            "product_id": {"type": "string"},
                        },
                        "required": ["ad_format", "headline", "description"],
                    },
                }
            },
            "required": ["variants"],
        },
    },
    {
        "name": "score_variants",
        "description": (
            "Score each variant against the supplied sample positive_prompts using the Thrad intent_score "
            "endpoint. Returns variants ranked by mean score. Use to pick top 2-3 before drafting."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "variants": {"type": "array", "items": {"type": "object"}},
                "prompts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "5-8 plausible chat prompts a real user might say.",
                },
                "campaign_context": {
                    "type": "object",
                    "description": "Brand and product context the scorer needs (brand_name, product names, etc.).",
                },
            },
            "required": ["variants", "prompts"],
        },
    },
    {
        "name": "create_campaign",
        "description": (
            "Persist a campaign draft to the Thrad exchange. Returns campaign_id on success or "
            "validation errors. The shape MUST match Thrad's campaign schema (campaign_basics + "
            "targeting + reference_creatives + budget)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "campaign_name": {"type": "string"},
                "products": {"type": "array", "items": {"type": "object"}},
                "company_info": {
                    "type": "object",
                    "properties": {
                        "brand_name": {"type": "string"},
                        "brand_information": {"type": "string"},
                    },
                    "required": ["brand_name", "brand_information"],
                },
                "targeting": {"type": "object"},
                "reference_creatives": {"type": "array", "items": {"type": "object"}},
                "budget": {"type": "object"},
            },
            "required": [
                "campaign_name",
                "products",
                "company_info",
                "targeting",
                "reference_creatives",
                "budget",
            ],
        },
    },
    {
        "name": "submit_bid",
        "description": (
            "Probe a single auction to confirm the campaign can win at the chosen max_cpc. "
            "Returns {win, cleared_price, reason}."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "campaign_id": {"type": "string"},
                "prompt": {"type": "string", "description": "A sample chat prompt to bid against."},
                "max_cpc": {"type": "number"},
            },
            "required": ["campaign_id", "prompt", "max_cpc"],
        },
    },
    {
        "name": "request_launch",
        "description": (
            "Request a launch for a drafted campaign. The exchange will run hard-policy checks. "
            "Returns either {status: 'needs_approval', token, summary} (then wait for the operator's decision "
            "to come back as a confirm_launch tool result), or {status: 'policy_violation', violations: [...]} "
            "(refuse in your own voice; do NOT retry)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"campaign_id": {"type": "string"}},
            "required": ["campaign_id"],
        },
    },
    {
        "name": "confirm_launch",
        "description": (
            "Complete a launch using the approval token returned by request_launch. The CLI injects this "
            "tool call automatically when the operator approves; if the operator declines, you'll receive "
            "an aborted_by_operator result instead. Do not call this proactively."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"token": {"type": "string"}},
            "required": ["token"],
        },
    },
]


# ---------- Tool dispatchers ----------


def _load_fixture(fixture_id: str) -> dict[str, Any]:
    path = FIXTURES_DIR / f"{fixture_id}.json"
    if not path.exists():
        return {
            "error": "fixture_not_found",
            "fixture_id": fixture_id,
            "available": sorted(p.stem for p in FIXTURES_DIR.glob("*.json")),
        }
    return {"source": "fixture", **json.loads(path.read_text())}


def _fetch_meta_ad(url: str | None = None, fixture_id: str | None = None, **_: Any) -> dict[str, Any]:
    # Try live Tavily fetch when URL is provided (Phase 3a).
    if url:
        try:
            from .tavily_client import fetch_meta_ad_live  # local import to keep Phase 1 lean

            live = fetch_meta_ad_live(url)
            if live is not None:
                return {"source": "tavily", **live}
        except Exception as e:  # noqa: BLE001
            # Silent fallback per design.
            print(f"[fetch_meta_ad] tavily failed: {type(e).__name__}: {e}; falling back to fixture")

    # Fixture path (Phase 1 default; also fallback for Phase 3a).
    if not fixture_id:
        fixture_id = "glam_ai_ad_1"
    return _load_fixture(fixture_id)


def _check_landing_page(url: str, claim: str, **_: Any) -> dict[str, Any]:
    from .tavily_client import check_landing_page_live

    return check_landing_page_live(url, claim)


# Validator: enforce char limits + CTA enum without round-tripping the exchange.
_VARIANT_LIMITS = {"headline": 60, "long_headline": 90, "description": 200}
_ALLOWED_CTAS = {"Shop Now", "Learn More", "Get Started", "Try Free", "Sign Up", "Download"}
_ALLOWED_FORMATS = {"sponsored_message", "sponsored_prompt", "sponsored_poll"}


def _validate_variants(variants: list[dict[str, Any]], **_: Any) -> dict[str, Any]:
    accepted: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for i, v in enumerate(variants):
        local_errors: list[str] = []
        fmt = v.get("ad_format")
        if fmt not in _ALLOWED_FORMATS:
            local_errors.append(f"ad_format must be one of {sorted(_ALLOWED_FORMATS)}, got {fmt!r}")
        for field, limit in _VARIANT_LIMITS.items():
            value = v.get(field)
            if value is None:
                if field in ("headline", "description"):
                    local_errors.append(f"{field} is required")
                continue
            if not isinstance(value, str):
                local_errors.append(f"{field} must be a string")
                continue
            if len(value) > limit:
                local_errors.append(f"{field} is {len(value)} chars, max {limit}")
        cta = v.get("cta")
        if cta is not None and cta not in _ALLOWED_CTAS:
            local_errors.append(f"cta must be one of {sorted(_ALLOWED_CTAS)}, got {cta!r}")

        if local_errors:
            errors.append({"index": i, "errors": local_errors})
        else:
            accepted.append(v)

    return {
        "accepted": accepted,
        "errors": errors,
        "summary": f"{len(accepted)}/{len(variants)} variants passed validation",
    }


def _score_variants(
    variants: list[dict[str, Any]],
    prompts: list[str],
    campaign_context: dict[str, Any] | None = None,
    **_: Any,
) -> dict[str, Any]:
    client = ExchangeClient()
    return client.score_variants(variants, prompts, campaign_context or {})


def _create_campaign(**draft: Any) -> dict[str, Any]:
    client = ExchangeClient()
    return client.create_campaign(draft)


def _submit_bid(campaign_id: str, prompt: str, max_cpc: float, **_: Any) -> dict[str, Any]:
    client = ExchangeClient()
    return client.submit_bid(campaign_id, prompt, max_cpc)


def _request_launch(campaign_id: str, **_: Any) -> dict[str, Any]:
    client = ExchangeClient()
    return client.request_launch(campaign_id)


def _confirm_launch(token: str, **_: Any) -> dict[str, Any]:
    client = ExchangeClient()
    return client.confirm_launch(token)


DISPATCH: dict[str, Callable[..., dict[str, Any]]] = {
    "fetch_meta_ad": _fetch_meta_ad,
    "check_landing_page": _check_landing_page,
    "validate_variants": _validate_variants,
    "score_variants": _score_variants,
    "create_campaign": _create_campaign,
    "submit_bid": _submit_bid,
    "request_launch": _request_launch,
    "confirm_launch": _confirm_launch,
}


def dispatch(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run a tool. Returns a JSON-serializable dict."""
    if name not in DISPATCH:
        return {"error": "unknown_tool", "name": name}
    try:
        return DISPATCH[name](**arguments)
    except httpx.HTTPError as e:
        return {"error": "exchange_unreachable", "detail": str(e)}
    except TypeError as e:
        return {"error": "bad_arguments", "tool": name, "detail": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__, "detail": str(e)}
