"""Operator CLI (Typer) for the Meta-to-Thrad agent."""

from __future__ import annotations

import json
import sys
from typing import Any

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel

from .loop import run_agent

app = typer.Typer(
    add_completion=False,
    help="Buy-side Claude agent that recasts Meta ads as Thrad sponsored-message campaigns.",
)
console = Console()


# ---------- Approval gate (Phase 4) ----------


def _print_approval_card(summary: dict[str, Any]) -> None:
    """Render the structured approval card to the operator's terminal."""
    body = (
        f"[bold]Campaign[/bold]      {summary.get('campaign_name', '?')}\n"
        f"[bold]Brand[/bold]         {summary.get('brand_name', '?')}\n"
        f"[bold]Format[/bold]        {summary.get('top_variant', {}).get('ad_format', 'sponsored_message')}\n"
        f"[bold]Headline[/bold]      {summary.get('top_variant', {}).get('headline', '')}\n"
        f"[bold]Description[/bold]   {summary.get('top_variant', {}).get('description', '')}\n"
        f"[bold]CPC[/bold]           ${summary.get('cpc', 0):.2f}\n"
        f"[bold]Daily budget[/bold]  ${summary.get('daily_budget', 0):.2f}\n"
        f"[bold]Start[/bold]         {summary.get('start_date', '?')} {summary.get('start_time', '')}\n"
        f"[bold]Wallet balance[/bold] ${summary.get('wallet_balance', 0):.2f}\n"
        f"[bold]Expected daily reach[/bold] {summary.get('expected_daily_reach', 'n/a')}"
    )
    console.print(
        Panel.fit(
            body,
            title="[yellow]LAUNCH APPROVAL REQUIRED[/yellow]",
            border_style="yellow",
        )
    )


def _build_pause_hook():
    """The CLI hook intercepts request_launch tool results and gates on operator y/N."""

    def hook(tool_name: str, _inputs: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
        if tool_name != "request_launch":
            return None
        if not isinstance(result, dict):
            return None
        if result.get("status") != "needs_approval":
            return None  # policy_violation falls through unchanged → agent refuses

        token = result.get("token")
        summary = result.get("summary") or {}
        _print_approval_card(summary)
        try:
            answer = typer.prompt(
                "Approve this launch? [y/N]",
                default="N",
                show_default=False,
            )
        except (EOFError, KeyboardInterrupt):
            answer = "N"

        if answer.strip().lower() in ("y", "yes"):
            # Substitute a synthetic 'confirm_launch was invoked and succeeded' result by
            # actually calling confirm. The agent sees it as the request_launch result and
            # will explain the launch in the next turn.
            from .exchange_client import ExchangeClient

            client = ExchangeClient()
            confirm = client.confirm_launch(token)
            return {
                "operator_decision": "approved",
                "confirm_launch": confirm,
                "original_summary": summary,
            }

        return {
            "operator_decision": "declined",
            "reason": "operator_declined",
            "original_summary": summary,
            "note": "Do not retry; report the decline to the operator and stop.",
        }

    return hook


# ---------- Commands ----------


def _run(goal: str, *, phase: int, verbose: bool) -> int:
    load_dotenv()

    if phase == 1:
        tools = ["fetch_meta_ad"]
    elif phase == 3:
        tools = [
            "fetch_meta_ad",
            "check_landing_page",
            "validate_variants",
            "score_variants",
            "create_campaign",
            "submit_bid",
        ]
    else:  # full agent (phase 4 = default)
        tools = None  # all tools

    pause = _build_pause_hook() if phase >= 4 else None

    console.rule(f"[bold]Meta-to-Thrad Agent[/bold] · phase={phase} · tools={tools or 'all'}")
    console.print(f"[dim]Goal:[/dim] {goal}\n")

    run = run_agent(goal, tool_names=tools, pause_hook=pause, verbose=verbose)

    console.rule("[bold]Final[/bold]")
    if run.final_text:
        console.print(Panel.fit(run.final_text, title="agent", border_style="cyan"))
    console.print(f"[dim]stop_reason={run.stop_reason}  tool_calls={len(run.tool_calls)}[/dim]")

    # Light JSONL trace for debugging.
    if verbose:
        for tc in run.tool_calls:
            console.print(f"[dim]  · {tc['name']}({json.dumps(tc['input'])[:80]}…)[/dim]")
    return 0


@app.command()
def run(
    goal: str = typer.Argument(
        "Take a Glam AI Meta ad and recast it as a Thrad sponsored-message campaign. "
        "Use fixture glam_ai_ad_1 if no URL is given. Then summarize what you'd recast and why.",
        help="The operator goal sent to the agent as a single user message.",
    ),
    phase: int = typer.Option(4, "--phase", "-p", help="1=fetch only, 3=tools-but-no-approval, 4=full"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Suppress per-iteration trace"),
):
    """Run the agent with the configured tool subset."""
    sys.exit(_run(goal, phase=phase, verbose=not quiet))


@app.command()
def vertical_slice():
    """Phase 1 verification: agent receives goal, calls fetch_meta_ad, returns a recast summary."""
    goal = (
        "You have ONE tool: fetch_meta_ad. Call it (use fixture_id='glam_ai_ad_1' if no URL is provided), "
        "then write a 5-sentence recast plan describing how you'd transform that Meta video-reel ad into a "
        "Thrad Sponsored Message. Don't draft the variants yet — just describe the angle change."
    )
    sys.exit(_run(goal, phase=1, verbose=True))


if __name__ == "__main__":
    app()
