.DEFAULT_GOAL := help
# Docker Desktop cannot give containers the GPU, so every docker command uses the native engine.
export DOCKER_CONTEXT ?= default
# Must match the project and volume names in compose.yaml.
PASSWORD_VOLUMES := incident-investigator_postgres_data incident-investigator_demo_postgres_data incident-investigator_grafana_data
SECRETS := POSTGRES_PASSWORD DEMO_POSTGRES_PASSWORD DEMO_READER_PASSWORD GRAFANA_ADMIN_PASSWORD SOURCE_TOOLS_TOKEN WEBHOOK_TOKEN
# These need no password, so they still work when .env is lost.
COMPOSE_WITHOUT_SECRETS := docker compose --env-file .env.example
# Builds first, so a changed image version is never checked with the old image.
RUN_ALONE := $(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps --build
# Fails unless an alert with these labels goes to this receiver.
CHECK_ROUTE := $(RUN_ALONE) --entrypoint amtool alertmanager config routes test --config.file=/etc/alertmanager/alertmanager.yml
.DELETE_ON_ERROR:
.PHONY: help install format lint typecheck test check-monitoring check build up down logs break-provider restore-provider record-deploy investigate report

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
	$(COMPOSE_WITHOUT_SECRETS) --profile '*' config --quiet

typecheck: ## Type-check the source and tests
	uv run ty check
	uv run --directory demo ty check

# Testcontainers ignores DOCKER_CONTEXT, so it gets the address of the engine instead.
test: ## Run the tests (needs a running Docker Engine)
	export DOCKER_HOST=$$(docker context inspect $(DOCKER_CONTEXT) --format '{{.Endpoints.docker.Host}}') \
		&& uv run pytest && uv run --directory demo pytest

check-monitoring: ## Validate the monitoring configuration and test the alert rules
	$(RUN_ALONE) --entrypoint promtool prometheus check config /etc/prometheus/prometheus.yml
	$(RUN_ALONE) --entrypoint promtool prometheus test rules /etc/prometheus/alerts_test.yml
	$(RUN_ALONE) --entrypoint amtool alertmanager check-config /etc/alertmanager/alertmanager.yml
	$(CHECK_ROUTE) --verify.receivers=investigator alertname=OrdersFailing service=checkout
	$(CHECK_ROUTE) --verify.receivers=investigator alertname=ServiceDown service=payments
	$(CHECK_ROUTE) --verify.receivers=none alertname=ServiceDown service=loki
	$(CHECK_ROUTE) --verify.receivers=none alertname=AlertsNotDelivered service=alertmanager
	$(RUN_ALONE) loki -config.file=/etc/loki/loki.yml -verify-config
	$(RUN_ALONE) alloy validate /etc/alloy/config.alloy

check: lint typecheck test check-monitoring ## Everything the pre-push hook runs

build: ## Build the investigator image
	docker build --tag incident-investigator:local .

# Separate steps, because "up --wait" reports failure when a one-shot service exits that no other
# service waits for, even with code 0. The "setup" profile keeps model-setup out of the first step.
up: .env ## Start the services, update the tables, download the model if missing and check it runs on the GPU
	docker compose up -d --build --wait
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

# From the environment, where make puts them, so that the shell does not run what a summary contains.
# -T, because a terminal would mix the log into the report. --no-deps, because Compose would start a
# stopped database and so hide the failure.
investigate: ## Investigate an alert: ALERT=OrdersFailing SERVICE=checkout SUMMARY="83% of orders are failing" [STARTED_AT=2026-12-24T08:52:52Z]
	@docker compose run --rm --no-deps -T investigator investigate --alert "$$ALERT" --service "$$SERVICE" \
		--summary "$$SUMMARY" $(if $(STARTED_AT),--started-at "$$STARTED_AT")

report: ## Print the report about the newest alert
	@$(COMPOSE_WITHOUT_SECRETS) exec -T investigator incident-investigator latest-report

.env:
	@volumes=$$(docker volume ls --quiet) || exit 1; \
	for volume in $(PASSWORD_VOLUMES); do \
		if echo "$$volumes" | grep -qx "$$volume"; then \
			echo "The volume $$volume exists but .env is missing, and its service keeps its original password." >&2; \
			echo "Restore .env, or delete the volume and its data: make down && docker --context $(DOCKER_CONTEXT) volume rm $$volume" >&2; \
			exit 1; \
		fi; \
	done
	@umask 077; uv run python -c "from secrets import token_hex; [print(f'{name}={token_hex(24)}') for name in '$(SECRETS)'.split()]" > $@
