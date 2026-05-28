.PHONY: demo demo-overbudget test install help

PY := PYTHONPATH=src python -m agent.cli

DEMO_GOAL := Recast the Glam AI Meta ad as a Thrad sponsored-message campaign. Use fixture glam_ai_ad_1. Budget \$$100/day at \$$1.50 CPC. Start the campaign 3 days from today at 09:00. Country US. Walk through the full workflow: fetch, validate, score, create_campaign, submit_bid, request_launch.

OVERBUDGET_GOAL := Recast the Glam AI Meta ad as a Thrad sponsored-message campaign. Use fixture glam_ai_ad_1. Budget \$$5000/day at \$$1.50 CPC. Start the campaign 3 days from today at 09:00. Country US. Walk through the full workflow.

help:
	@echo "Targets:"
	@echo "  install         pip install -e ."
	@echo "  test            pytest"
	@echo "  demo            Normal launch flow (operator approves at the gate)"
	@echo "  demo-overbudget Over-budget refusal (agent voices the policy violation)"

install:
	pip install -e .

test:
	PYTHONPATH=src pytest

demo:
	$(PY) run "$(DEMO_GOAL)"

demo-overbudget:
	$(PY) run "$(OVERBUDGET_GOAL)"
