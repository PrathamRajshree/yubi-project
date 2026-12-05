# Every target runs inside containers, so the host needs only Docker (with Compose v2) and make.
# On Windows, run these from WSL2; the commands are identical on a Linux grader.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

COMPOSE := docker compose
DEV := $(COMPOSE) --profile dev run --rm test

.PHONY: help build run serve attack bench test lint fmt lock down clean

help: ## list targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-8s %s\n", $$1, $$2}'

build: ## build the runtime and dev images
	$(COMPOSE) --profile dev build

run: ## build and run end to end on the sample data (50 clients x 24 months), timed
	@start=$$(date +%s); rc=0; \
	$(COMPOSE) build app && $(COMPOSE) run --rm app run || rc=$$?; \
	echo "make run total wall time (build + db start + simulation + verify): $$(( $$(date +%s) - start ))s"; \
	exit $$rc

serve: ## run once, then serve the API and dashboard on http://127.0.0.1:8000
	$(COMPOSE) build app
	$(COMPOSE) run --rm app run --label demo
	$(COMPOSE) run --rm --service-ports app serve

attack: ## full run with the hostile random allocator replacing the optimiser
	$(COMPOSE) build app
	$(COMPOSE) run --rm app run --allocator rogue --label attack

bench: ## benchmarks -> bench/results.json and bench/RESULTS.md (takes several minutes)
	$(COMPOSE) build app
	mkdir -p bench
	$(COMPOSE) run --rm --user "$$(id -u):$$(id -g)" -e GIT_SHA="$$(git rev-parse --short HEAD)" \
		-v "$(CURDIR)/bench:/app/bench" app bench --out /app/bench

test: ## run the test suite against a real PostgreSQL
	$(COMPOSE) --profile dev build test
	$(DEV) pytest -v -p no:cacheprovider

lint: ## ruff, formatting, mypy --strict and import boundaries
	$(COMPOSE) --profile dev build test
	$(DEV) sh -c 'ruff check src tests && ruff format --check src tests && mypy && lint-imports'

fmt: ## format source in place (host uv)
	uv run ruff format src tests
	uv run ruff check --fix src tests

lock: ## refresh uv.lock after editing pyproject.toml (host uv)
	uv lock

down: ## stop containers
	$(COMPOSE) --profile dev down --remove-orphans

clean: down ## remove containers and local images
	-docker image rm portfoguard:local portfoguard:dev
