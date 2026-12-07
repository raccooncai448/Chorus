# Chorus. Targets per SPEC.md section 7. Python is managed with uv, the web app with npm.
SEEDS ?= 500
SCENARIO ?= worked_example
MODE ?= mock
TAG ?= $(MODE)
PORT ?= 8000
UV ?= uv run

.PHONY: setup test lint pytest web-test e2e fuzz sim types dev demo record eval-router

setup:  ## uv sync; npm ci in web/; install the Playwright browser
	uv sync
	cd web && npm ci
	cd web && npx playwright install chromium

test: lint pytest web-test  ## ruff, mypy, pytest, vitest run

lint:
	$(UV) ruff check src tests
	$(UV) mypy src

pytest:
	$(UV) pytest -q

web-test:
	cd web && npm test

e2e:  ## build the web app, start the server in mock mode, run the Playwright smoke test
	cd web && npm run build
	cd web && npx playwright test

fuzz:  ## fuzzer over seeds 0 to SEEDS-1; non-zero exit on any violation
	$(UV) chorus fuzz --seeds $(SEEDS)

sim:  ## one scenario in the simulator: transcript, verdict table, violations, metrics
	$(UV) chorus sim $(SCENARIO)

types:  ## JSON Schema of the events, then TypeScript types for the web app
	$(UV) chorus export-schema | (cd web && npm run --silent types)

dev:  ## backend on :8000 with reload, Vite on :5173 with a proxy to it
	$(UV) chorus serve --reload --port $(PORT) & \
	(cd web && npm run dev) ; kill %1

demo:  ## build the web app and serve everything from :8000 with a fresh database
	cd web && npm run build
	rm -f data/chorus.db
	$(UV) chorus serve --port $(PORT) --static web/dist

record:  ## run a scenario on the server engine and write traces/<scenario>.<tag>.jsonl
	$(UV) chorus record $(SCENARIO) --mode $(MODE) --tag $(TAG)

eval-router:  ## router evals against the real model; rewrites evals/results.md
	$(UV) chorus eval-router
