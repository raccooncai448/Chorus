# Chorus. Targets per SPEC.md section 7. Python is managed with uv, the web app with npm.
SEEDS ?= 500
SCENARIO ?= worked_example
MODE ?= mock
TAG ?= $(MODE)
PORT ?= 8000
UV ?= uv run

.PHONY: quick setup test lint pytest web-test e2e fuzz sim types dev demo record eval-router

setup:  ## uv sync; npm ci in web/; install the Playwright browser
	uv sync
	cd web && npm ci
	cd web && npx playwright install chromium

quick:  ## core tests only, a few seconds: unit tests and every scenario in the simulator
	$(UV) pytest -q tests/unit tests/sim/test_scenarios.py

test: lint pytest web-test  ## ruff, mypy, pytest, vitest run

lint:
	$(UV) ruff check src tests
	$(UV) mypy src

pytest:
	$(UV) pytest -q

web-test:
	cd web && npm test

e2e:  ## build the web app, start the server in mock mode on a free port, run the Playwright smoke test
	cd web && npm run build
	@set -e; mkdir -p data; log=data/e2e-server.log; \
	port=$${E2E_PORT:-$$($(UV) python -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')}; \
	$(UV) chorus serve --mock --port $$port --db data/e2e.db --static web/dist > $$log 2>&1 & pid=$$!; \
	trap 'kill $$pid 2>/dev/null; wait $$pid 2>/dev/null || true' EXIT INT TERM; \
	i=0; until curl -sf http://127.0.0.1:$$port/api/config > /dev/null; do \
	  i=$$((i + 1)); \
	  if [ $$i -gt 100 ] || ! kill -0 $$pid 2>/dev/null; then echo "the server did not start:"; cat $$log; exit 1; fi; \
	  sleep 0.2; \
	done; \
	echo "server up on :$$port (mock mode)"; \
	(cd web && CHORUS_BASE_URL=http://127.0.0.1:$$port npx playwright test) || { echo "--- server log"; tail -40 $$log; exit 1; }

fuzz:  ## fuzzer over seeds 0 to SEEDS-1; non-zero exit on any violation
	$(UV) chorus fuzz --seeds $(SEEDS)

sim:  ## one scenario in the simulator: transcript, verdict table, violations, metrics
	$(UV) chorus sim $(SCENARIO)

types:  ## JSON Schema of the events, then TypeScript types for the web app
	$(UV) chorus export-schema | (cd web && npm run --silent types)

dev:  ## backend on :8000 with reload, Vite on :5173 with a proxy to it
	@$(UV) chorus serve --reload --port $(PORT) & pid=$$!; \
	trap 'kill $$pid 2>/dev/null; wait $$pid 2>/dev/null || true' EXIT INT TERM; \
	cd web && CHORUS_BACKEND=http://localhost:$(PORT) npm run dev

demo:  ## build the web app and serve everything from :8000 with a fresh database
	cd web && npm run build
	$(UV) chorus serve --port $(PORT) --static web/dist

record:  ## run a scenario on the server engine and write traces/<scenario>.<tag>.jsonl (SERIAL=1, SPEED=n optional)
	$(UV) chorus record --scenario $(SCENARIO) --mode $(MODE) --tag $(TAG) $(if $(SERIAL),--serial) $(if $(SPEED),--speed $(SPEED))

eval-router:  ## router evals against the real model; rewrites evals/results.md
	$(UV) chorus eval-router
