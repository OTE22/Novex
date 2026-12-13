.PHONY: test eval load serve
test:
	uv run --frozen pytest -q

eval:
	uv run --frozen python -m voice_agent.evaluation evals/regression/offline.json --baseline evals/regression/baseline.json
	uv run --frozen python -m voice_agent.evaluation evals/replay/denied.json

load:
	uv run --frozen python evals/latency/load.py --sessions 100
	uv run --frozen python evals/latency/service.py --sessions 100

serve:
	uv run --frozen voice-agent serve
