.DEFAULT_GOAL := help
# Docker Desktop cannot give containers the GPU, so every docker command uses the native engine.
export DOCKER_CONTEXT ?= default
# Must match the project and volume names in compose.yaml.
DATABASE_VOLUMES := incident-investigator_postgres_data incident-investigator_demo_postgres_data
# These need no password, so they still work when .env is lost.
COMPOSE_WITHOUT_SECRETS := docker compose --env-file .env.example
.DELETE_ON_ERROR:
.PHONY: help install format lint typecheck test check-monitoring check build up down logs break-provider restore-provider record-deploy

help: ## List every target
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-16s %s\n", $$1, $$2}'

install: ## Install dependencies from the lockfile and the git hooks
	uv sync --locked
	uv sync --locked --directory demo
	uv run pre-commit install

format: ## Format and auto-fix lint findings
	uv run ruff format .
	uv run ruff check --fix .

lint: ## Check the lockfiles, formatting, lint rules and the compose file (no fixes)
	uv lock --check
	uv lock --check --directory demo
	uv run ruff format --check .
	uv run ruff check .
	$(COMPOSE_WITHOUT_SECRETS) config --quiet

typecheck: ## Type-check the source and tests
	uv run ty check
	uv run --directory demo ty check

# Testcontainers ignores DOCKER_CONTEXT, so it gets the address of the engine instead.
test: ## Run the tests (needs a running Docker Engine)
	uv run pytest
	DOCKER_HOST=$$(docker context inspect $(DOCKER_CONTEXT) --format '{{.Endpoints.docker.Host}}') uv run --directory demo pytest

check-monitoring: ## Validate the monitoring configuration and test the alert rules
	$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps --entrypoint promtool prometheus check config /etc/prometheus/prometheus.yml
	$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps --entrypoint promtool prometheus test rules /etc/prometheus/alerts_test.yml
	$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps --entrypoint amtool alertmanager check-config /etc/alertmanager/alertmanager.yml
	$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps loki -config.file=/etc/loki/loki.yml -verify-config
	$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps alloy validate /etc/alloy/config.alloy

check: lint typecheck test check-monitoring ## Everything the pre-push hook runs

build: ## Build the investigator image
	docker build --tag incident-investigator:local .

# Two steps, because "up --wait" reports failure when a one-shot service exits, even with code 0.
up: .env ## Start the services, download the model if missing and check it runs on the GPU
	docker compose up -d --build --wait postgres ollama demo-postgres provider payments checkout traffic \
		prometheus alertmanager docker-proxy loki alloy grafana
	docker compose run --rm model-setup

down: ## Stop the services (their data is kept)
	$(COMPOSE_WITHOUT_SECRETS) down

logs: ## Follow the service logs
	$(COMPOSE_WITHOUT_SECRETS) logs -f

break-provider: ## Start an outage of the demo's payment provider
	$(COMPOSE_WITHOUT_SECRETS) exec -T provider payment-demo break-provider

restore-provider: ## End the outage
	$(COMPOSE_WITHOUT_SECRETS) exec -T provider payment-demo restore-provider

record-deploy: ## Add a deploy to the demo's history: SERVICE=payments VERSION=1.4.2
	$(COMPOSE_WITHOUT_SECRETS) exec -T checkout payment-demo record-deploy "$(SERVICE)" "$(VERSION)"

.env:
	@volumes=$$(docker volume ls --quiet) || exit 1; \
	for volume in $(DATABASE_VOLUMES); do \
		if echo "$$volumes" | grep -qx "$$volume"; then \
			echo "The database volume $$volume exists but .env is missing, and PostgreSQL keeps its original password." >&2; \
			echo "Restore .env, or delete the database: make down && docker --context $(DOCKER_CONTEXT) volume rm $$volume" >&2; \
			exit 1; \
		fi; \
	done
	@umask 077; uv run python -c "from secrets import token_hex; print('POSTGRES_PASSWORD=' + token_hex(24)); print('DEMO_POSTGRES_PASSWORD=' + token_hex(24)); print('GRAFANA_ADMIN_PASSWORD=' + token_hex(24))" > $@
