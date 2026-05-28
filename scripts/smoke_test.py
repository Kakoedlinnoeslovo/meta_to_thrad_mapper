"""Phase 0 smoke test — verifies anthropic SDK + Tavily SDK install and (optionally) live API connectivity.

Run: python scripts/smoke_test.py
"""
from __future__ import annotations

import os
import sys

from dotenv import load_dotenv


def main() -> int:
    load_dotenv()
    print("== Import check ==")
    import anthropic
    import tavily
    import fastapi
    import pydantic
    import typer
    import httpx

    print(f"  anthropic        {anthropic.__version__}")
    print(f"  tavily-python    {getattr(tavily, '__version__', '?')}")
    print(f"  fastapi          {fastapi.__version__}")
    print(f"  pydantic         {pydantic.__version__}")
    print(f"  typer            {typer.__version__}")
    print(f"  httpx            {httpx.__version__}")

    anth_key = os.getenv("ANTHROPIC_API_KEY")
    tav_key = os.getenv("TAVILY_API_KEY")
    print()
    print("== Env check ==")
    print(f"  ANTHROPIC_API_KEY: {'set' if anth_key else 'MISSING'}")
    print(f"  TAVILY_API_KEY:    {'set' if tav_key else 'MISSING'}")

    if not anth_key:
        print("\nSkipping live anthropic call (no key).")
        return 0

    print("\n== Live anthropic call ==")
    client = anthropic.Anthropic()
    model = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5-20250929")
    msg = client.messages.create(
        model=model,
        max_tokens=64,
        messages=[{"role": "user", "content": "Reply with exactly: pong"}],
    )
    text = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
    print(f"  model:    {msg.model}")
    print(f"  reply:    {text!r}")
    print(f"  usage:    in={msg.usage.input_tokens} out={msg.usage.output_tokens}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
