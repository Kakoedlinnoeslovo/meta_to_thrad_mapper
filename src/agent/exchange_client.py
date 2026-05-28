"""In-process passthrough to the mock Thrad exchange.

Originally this was an httpx client targeting a FastAPI server on :8001. For the
15-min demo cut we collapsed the two-process architecture into one — every
method now calls `mock_exchange.service` directly. Method signatures are
unchanged, so `tools.py` does not need to know.
"""

from __future__ import annotations

from typing import Any

from mock_exchange import service


class ExchangeClient:
    def __init__(self, base_url: str | None = None, timeout: float = 30.0) -> None:
        # Args retained for signature compatibility with the previous HTTP client;
        # they are no-ops in the in-process build.
        self.base_url = base_url or "in-process"
        self.timeout = timeout

    # ---- endpoints ----

    def create_campaign(self, draft: dict[str, Any]) -> dict[str, Any]:
        return service.create_campaign(draft)

    def intent_score(self, prompt: str, campaign_id: str) -> dict[str, Any]:
        return service.intent_score(prompt, campaign_id=campaign_id)

    def submit_bid(self, campaign_id: str, prompt: str, max_cpc: float) -> dict[str, Any]:
        return service.submit_bid(campaign_id, prompt, max_cpc)

    def request_launch(self, campaign_id: str) -> dict[str, Any]:
        return service.request_launch(campaign_id)

    def confirm_launch(self, token: str) -> dict[str, Any]:
        return service.confirm_launch(token)

    def budget(self, campaign_id: str) -> dict[str, Any]:
        return service.get_budget(campaign_id)

    def score_variants(
        self,
        variants: list[dict[str, Any]],
        prompts: list[str],
        campaign_context: dict[str, Any],
    ) -> dict[str, Any]:
        """Average intent_score across (variant, prompt) pairs and rank variants."""
        ranked: list[dict[str, Any]] = []
        for v in variants:
            scores: list[float] = []
            rationales: list[str] = []
            for p in prompts:
                r = service.intent_score(p, variant=v, campaign_context=campaign_context)
                if isinstance(r.get("score"), (int, float)):
                    scores.append(float(r["score"]))
                    if r.get("rationale"):
                        rationales.append(r["rationale"])
            mean = sum(scores) / len(scores) if scores else 0.0
            ranked.append(
                {
                    "variant": v,
                    "mean_score": round(mean, 3),
                    "score_samples": [round(s, 3) for s in scores],
                    "rationales": rationales[:2],
                }
            )
        ranked.sort(key=lambda r: r["mean_score"], reverse=True)
        return {"ranked": ranked, "prompts_used": prompts}
