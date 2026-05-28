# Meta-to-Thrad Buy-Side Agent

Claude-driven agent that ingests a Meta ad, recasts it as a Thrad sponsored-message campaign, enforces hard policy in an in-process mock exchange, and gates launch behind a CLI approval prompt.

## Setup

```bash
pip install -e .
cp .env.example .env
# Edit .env and set ANTHROPIC_API_KEY (required).
# TAVILY_API_KEY is optional — fixtures work without it.
```

## Run the demo

```bash
make demo            # Normal flow: agent recasts, drafts, requests launch, you approve at the gate.
make demo-overbudget # Refusal flow: agent surfaces the policy violation in its own voice.
```

When `make demo` reaches the approval card, type `y` to launch or `n` to abort.

## Tests

```bash
make test            # 19 pytest cases over schemas + policy
```

## Architecture

Single Python process. The agent's `ExchangeClient` calls `mock_exchange/service.py` directly — no HTTP, no separate server. Hard policy (CPC range, 48h start window, daily-budget vs wallet) lives in `mock_exchange/policy.py` and is evaluated at `request_launch`. The `$2000` wallet is seeded per process start, so each `make demo*` run is fresh.
