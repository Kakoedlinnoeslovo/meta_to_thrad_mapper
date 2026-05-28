"""Tavily-backed live fetch + landing-page verification.

Phase 1 stubs: return None / not_implemented so the agent's silent fallback path takes over.
Phase 3a fills in real implementations.
"""

from __future__ import annotations

import os
from typing import Any


def _tavily_client():
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        return None
    try:
        from tavily import TavilyClient
    except ImportError:
        return None
    return TavilyClient(api_key=api_key)


def fetch_meta_ad_live(url: str) -> dict[str, Any] | None:
    """Try to extract a Meta Ad Library entry. Returns None to trigger fixture fallback.

    Meta's Ad Library is a JS-rendered SPA; Tavily's content extractor often returns
    only the page chrome. We accept whatever we get, light-parse it, and let the agent
    decide. If extraction yields nothing useful, we return None so tools.py falls back
    to a fixture.
    """
    client = _tavily_client()
    if client is None:
        return None
    try:
        result = client.extract(urls=[url])
    except Exception:
        return None

    pages = result.get("results") or []
    if not pages:
        return None
    page = pages[0]
    raw = (page.get("raw_content") or "").strip()
    if not raw or len(raw) < 200:
        return None  # Likely empty SPA shell; trigger fallback.

    return {
        "platform": "Meta Ad Library",
        "url": url,
        "raw_excerpt": raw[:2000],
        "creative": {
            "headline": _heuristic_headline(raw),
            "primary_text": _heuristic_primary_text(raw),
            "landing_url": page.get("url"),
        },
        "note": "Live Tavily extraction. Layout-fragile; treat fields as approximate.",
    }


def check_landing_page_live(url: str, claim: str) -> dict[str, Any]:
    """Fetch a landing page and ask: is `claim` supported by the visible content?

    Returns {supported, evidence, verdict}. Falls back to a structured 'no evidence' answer
    if Tavily is unavailable, so the agent can still proceed (and is expected to soften
    unverified claims).
    """
    client = _tavily_client()
    if client is None:
        return {
            "supported": False,
            "evidence": None,
            "verdict": "tavily_unavailable",
            "note": "TAVILY_API_KEY not set; agent should soften any factual claim.",
        }
    try:
        result = client.extract(urls=[url])
    except Exception as e:  # noqa: BLE001
        return {
            "supported": False,
            "evidence": None,
            "verdict": "fetch_failed",
            "detail": f"{type(e).__name__}: {e}",
        }

    pages = result.get("results") or []
    if not pages:
        return {"supported": False, "evidence": None, "verdict": "empty_response"}
    raw = (pages[0].get("raw_content") or "").lower()
    claim_lc = claim.lower().strip()

    # Cheap support check: keyword overlap on the claim's notable tokens.
    tokens = [t for t in claim_lc.split() if len(t) > 3]
    hits = [t for t in tokens if t in raw]
    supported = len(hits) >= max(1, len(tokens) // 2)
    snippet = _snippet_around(raw, hits[0]) if hits else raw[:240]

    return {
        "supported": supported,
        "evidence": snippet,
        "verdict": "supported" if supported else "not_supported",
        "matched_tokens": hits,
        "claim_tokens": tokens,
    }


def _heuristic_headline(raw: str) -> str:
    # Best-effort: first non-empty line under 80 chars.
    for line in raw.splitlines():
        line = line.strip()
        if 4 < len(line) < 80:
            return line
    return ""


def _heuristic_primary_text(raw: str) -> str:
    # Best-effort: first paragraph 60+ chars.
    for line in raw.splitlines():
        line = line.strip()
        if len(line) > 60:
            return line[:400]
    return raw[:400]


def _snippet_around(raw: str, needle: str, window: int = 120) -> str:
    idx = raw.find(needle)
    if idx < 0:
        return raw[:240]
    start = max(0, idx - window)
    end = min(len(raw), idx + len(needle) + window)
    return ("..." if start > 0 else "") + raw[start:end].strip() + ("..." if end < len(raw) else "")
