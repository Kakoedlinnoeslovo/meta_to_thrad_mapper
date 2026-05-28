"""Anthropic tool-use loop with operator-pause hook for the approval gate."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import anthropic

from .system_prompt import SYSTEM_PROMPT
from .tools import DISPATCH, TOOL_SCHEMAS, dispatch


# Hook signature: (tool_name, tool_input, tool_result_dict) -> dict | None
#  - return None  → loop continues normally with the original tool_result_dict
#  - return dict  → loop replaces the tool result with the dict (used for the approval gate:
#                   when request_launch returns needs_approval, the CLI hook prompts the
#                   operator and either substitutes a confirm_launch result OR an
#                   aborted_by_operator result.)
PauseHook = Callable[[str, dict[str, Any], dict[str, Any]], dict[str, Any] | None]


@dataclass
class AgentRun:
    final_text: str = ""
    stop_reason: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    transcript: list[dict[str, Any]] = field(default_factory=list)


def run_agent(
    user_goal: str,
    *,
    tool_names: Iterable[str] | None = None,
    pause_hook: PauseHook | None = None,
    model: str | None = None,
    max_iters: int = 18,
    verbose: bool = True,
) -> AgentRun:
    """Run a single Claude tool-use conversation to completion.

    Args:
        user_goal: The operator's request (single user-turn message).
        tool_names: If supplied, restricts which tools are exposed to Claude (e.g.
            Phase 1 = ['fetch_meta_ad']). If None, exposes all tools.
        pause_hook: Optional callback invoked AFTER every tool result; can substitute
            the tool result that gets sent back to Claude. Used by the CLI for the
            human-in-the-loop approval gate.
        model: Override the Claude model.
        max_iters: Hard cap on tool-call iterations to keep runaway loops bounded.
        verbose: Print structured trace lines.

    Returns:
        AgentRun with the final assistant text, stop_reason, tool_calls, and full transcript.
    """
    client = anthropic.Anthropic()
    model = model or os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5-20250929")

    schemas = TOOL_SCHEMAS
    if tool_names is not None:
        wanted = set(tool_names)
        schemas = [s for s in TOOL_SCHEMAS if s["name"] in wanted]
        if not schemas:
            raise ValueError(f"no matching tool schemas for {sorted(wanted)}")

    messages: list[dict[str, Any]] = [{"role": "user", "content": user_goal}]
    run = AgentRun(transcript=[{"role": "user", "content": user_goal}])

    for iteration in range(1, max_iters + 1):
        response = client.messages.create(
            model=model,
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            tools=schemas,
            messages=messages,
        )

        # Record the assistant turn.
        assistant_blocks = [_block_to_dict(b) for b in response.content]
        messages.append({"role": "assistant", "content": assistant_blocks})
        run.transcript.append({"role": "assistant", "content": assistant_blocks})
        run.stop_reason = response.stop_reason

        # Print any text the model produced this turn.
        if verbose:
            for b in assistant_blocks:
                if b.get("type") == "text" and b.get("text"):
                    print(f"\n[claude · iter {iteration}]\n{b['text']}")
                elif b.get("type") == "tool_use":
                    print(f"\n[tool_use · iter {iteration}] {b['name']} {json.dumps(b['input'])[:300]}")

        if response.stop_reason != "tool_use":
            # Final assistant response.
            final = "\n".join(b.get("text", "") for b in assistant_blocks if b.get("type") == "text").strip()
            run.final_text = final
            return run

        # Run each tool call this turn produced.
        tool_uses = [b for b in assistant_blocks if b.get("type") == "tool_use"]
        tool_results: list[dict[str, Any]] = []
        for tu in tool_uses:
            name = tu["name"]
            inputs = tu.get("input", {}) or {}
            result = dispatch(name, inputs)
            run.tool_calls.append({"name": name, "input": inputs, "result": result})

            if pause_hook is not None:
                substituted = pause_hook(name, inputs, result)
                if substituted is not None:
                    result = substituted

            if verbose:
                preview = json.dumps(result)[:400]
                print(f"[tool_result · {name}] {preview}{'…' if len(json.dumps(result)) > 400 else ''}")

            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tu["id"],
                    "content": json.dumps(result),
                }
            )

        # Send results back as the next user turn.
        messages.append({"role": "user", "content": tool_results})
        run.transcript.append({"role": "user", "content": tool_results})

    if verbose:
        print(f"\n[loop] hit max_iters={max_iters}; aborting.")
    run.final_text = run.final_text or "(loop exhausted iteration cap)"
    return run


def _block_to_dict(block: Any) -> dict[str, Any]:
    """Normalize anthropic response blocks to plain dicts."""
    btype = getattr(block, "type", None)
    if btype == "text":
        return {"type": "text", "text": getattr(block, "text", "")}
    if btype == "tool_use":
        return {
            "type": "tool_use",
            "id": getattr(block, "id"),
            "name": getattr(block, "name"),
            "input": getattr(block, "input", {}),
        }
    # Unknown / future block types: pass through best-effort.
    if hasattr(block, "model_dump"):
        return block.model_dump()  # type: ignore[no-any-return]
    return {"type": btype or "unknown"}
