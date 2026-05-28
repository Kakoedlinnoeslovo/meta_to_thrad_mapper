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

```
┌────────────────────────────────────────────────────────────────────┐
│  src/agent/cli.py        Typer CLI · approval gate · pause_hook    │
│       │                                                            │
│       ▼                                                            │
│  src/agent/loop.py       Anthropic tool-use loop (max 18 iters)    │
│       │                                                            │
│       ├── system_prompt.py   The buy-side agent persona + policy   │
│       │                                                            │
│       ├── tools.py            7 tool schemas + dispatch table      │
│       │     │                                                      │
│       │     ▼                                                      │
│       └── mock_exchange/                                           │
│            ├── service.py     in-process "Thrad exchange"          │
│            └── policy.py      CPC band · 48h start · wallet check  │
└────────────────────────────────────────────────────────────────────┘
```

Claude does the thinking and copywriting; deterministic Python code does the validation, scoring, and policy enforcement.

## How a run unfolds

A walkthrough of `make demo` against `glam_ai_ad_2`, $80/day at $1.25 CPC.

**Iter 1 — `fetch_meta_ad`.** The agent needs the source creative before it can recast anything. Reads `fixtures/glam_ai_ad_2.json` directly when given a fixture id. Returns the Meta ad payload: format, headline, primary text, landing-page URL.

**Iter 2 — `check_landing_page`.** Per the system prompt, before putting a factual claim in the Thrad headline, the agent verifies the landing page supports it. Claude picks a candidate claim (e.g. "free trial available"). If Tavily is unavailable, the tool returns a graceful `tavily_unavailable` verdict and the agent softens any unverifiable claim rather than inventing verification.

**Iter 3 — generate variants + `validate_variants`.** Claude does the creative work in its own reasoning — drafts 4–6 sponsored-message variants, each with `headline` (≤60 chars), `description` (≤200), `cta`, `product_id`. Then it hands them to the validator. Model writes, validator checks.

**Iter 4 — `score_variants`.** Claude invents 5–8 plausible chat prompts a user might actually type ("What's that AI filter everyone's been posting?") and asks the scorer to rank variants against them. The scorer is deterministic keyword-intent matching and returns mean_score, samples, and rationales. Top 2–3 are kept.

**Iters 5–8 — `create_campaign` self-correction.** Claude's first draft often uses field names that don't match the actual `CampaignDraft` Pydantic schema. The validator returns structured `validation_errors` with `loc` paths, and Claude reads them and patches the payload each turn:

```
iter 5: missing products.0.name, products.0.description, budget.bid_strategy, ...
iter 6: bid_strategy must be 'CPC' or 'CPM'   (it sent lowercase)
iter 7: bid_strategy=CPC requires a positive cpc value
iter 8: ✅ campaign_id = camp_vzfaruag0kb9
```

The system prompt explicitly says: "When the validator returns errors, fix them and try again. Don't argue with the validator."

**Iter 9 — `submit_bid` (probe).** Before requesting launch, the agent probes the exchange with one strong prompt at the proposed CPC to confirm a bid would actually clear. Cheap dry-run for the matching logic.

**Iters 10–13 — policy enforcement.** Hard policy at `mock_exchange/policy.py` rejects mismatched dates. A common failure pattern: the model initially anchors "today" to its training-time default (e.g. Jan 1) rather than the exchange's wall clock. The first `request_launch` returns `policy_violation` with the precise reason. The agent re-anchors using the error message, re-creates the campaign, and probes again. May take 2–3 attempts to converge on a start_date that is genuinely ≥ 48h from the exchange's "now."

**Iter 14 — `request_launch` → approval gate fires.** Once policy passes, `request_launch` returns `{"status": "needs_approval", "token": ..., "summary": {...}}` — the campaign is reserved but unfunded. The CLI's `pause_hook` (in `cli.py::_build_pause_hook`) intercepts, renders the approval panel, and prompts `[y/N]`.

```
╭──── LAUNCH APPROVAL REQUIRED ────╮
│ Campaign      Glam AI - Viral... │
│ Headline      Transform your...  │
│ CPC           $1.25              │
│ Daily budget  $80.00             │
│ Start         2026-05-31 10:00   │
│ Wallet balance $2000.00          │
│ Expected daily reach 64          │
╰──────────────────────────────────╯
Approve this launch? [y/N]:
```

- Type `y` → hook calls `ExchangeClient.confirm_launch(token)`, debiting the wallet ($2000 → $1920) and flipping the campaign to `launched`. A synthetic `{"operator_decision": "approved", "confirm_launch": {...}}` result is injected back into the loop.
- Type `n` → hook injects `{"operator_decision": "declined", "note": "Do not retry..."}` and the system prompt instructs the agent to refuse without retrying.

**Iter 15 — final report.** Claude writes the human-readable launch summary, `stop_reason=end_turn`, the loop exits.

### Example trace

```
iter 5  create_campaign  → validation_error: products.0.name, budget.bid_strategy, ... missing
iter 6  create_campaign  → validation_error: bid_strategy must be 'CPC' or 'CPM'
iter 7  create_campaign  → validation_error: bid_strategy=CPC requires positive cpc
iter 8  create_campaign  ✅ camp_vzfaruag0kb9
iter 9  submit_bid       ✅ win @ $1.25  (intent_score=1.0)
iter 10 request_launch   → policy_violation: start 2025-01-03 is 12300h short of 48h lead
iter 11 create_campaign  ✅ camp_g5zyac3hqjpa  (re-anchored to 2026-05-30 10:00)
iter 13 request_launch   → policy_violation: start 2026-05-30 is 12.1h short of 48h lead
iter 14 create_campaign  ✅ camp_d4t3x2a7lbmj  (re-anchored to 2026-05-31 10:00)
iter 15 request_launch   → needs_approval  →  [y/N]: y  →  launched, wallet $2000 → $1920
iter 16 final report     stop_reason=end_turn  tool_calls=15
```

Three self-correction loops in one run: (1) iters 5→8 patch schema errors one field at a time, (2) iters 10→14 re-anchor `start_date` against the exchange's wall clock after two `start_window_too_soon` violations, (3) iter 15 pauses at the approval gate for the operator's `y`.

## Three invariants the run demonstrates

1. **Claude never bypasses Python policy.** Even when its own reasoning is confident, `policy_violation` responses force it back to the drawing board. The `create_campaign` and `request_launch` results are the source of truth, not Claude's beliefs.
2. **Schema errors are self-healing.** Multiple `create_campaign` attempts (missing fields → wrong enum case → missing dependent value → success) show the agent reading `validation_errors[].loc` and patching one shape at a time.
3. **The human gate is mandatory.** `request_launch` never actually spends money. Only `confirm_launch` (called by the CLI hook on `y`) reserves the budget. That separation is enforced inside the mock exchange, not by trust in the model.

## Running interactively

The CLI itself isn't a REPL — it's a Typer app with a `run` subcommand that takes one goal per invocation. The interactive piece is the `[y/N]` prompt at the `request_launch` gate (phase 4, default).

```bash
source .venv/bin/activate

# Custom goal, default phase=4 (full agent + approval gate)
PYTHONPATH=src python -m agent.cli run "Recast glam_ai_ad_2 as a Thrad sponsored-message campaign. \$80/day at \$1.25 CPC, start 2 days from today 10:00, country US."

# Useful flags
python -m agent.cli run "<goal>" --quiet      # suppress per-iteration trace
python -m agent.cli run "<goal>" --phase 1    # only fetch_meta_ad exposed (smoke test)
python -m agent.cli run "<goal>" --phase 3    # full workflow, skip approval gate
python -m agent.cli vertical-slice            # canned phase-1 smoke test
python -m agent.cli run --help
```

Each `run` invocation is a single goal → single agent loop → exit. The mock exchange wallet ($2000) resets on every process start, so runs are independent. Fixtures are deterministic, so re-runs are reproducible.
