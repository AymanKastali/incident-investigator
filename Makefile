.DEFAULT_GOAL := help
# Docker Desktop cannot give containers the GPU, so every docker command uses the native engine.
export DOCKER_CONTEXT ?= default
# Must match the project and volume names in compose.yaml.
POSTGRES_VOLUME := incident-investigator_postgres_data
# These need no password, so they still work when .env is lost.
COMPOSE_WITHOUT_SECRETS := docker compose --env-file .env.example
.DELETE_ON_ERROR:
.PHONY: help install format lint typecheck test check build up down logs

help: ## List every target
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-12s %s\n", $$1, $$2}'

install: ## Install dependencies from the lockfile and the git hooks
	uv sync --locked
	uv run pre-commit install

format: ## Format and auto-fix lint findings
	uv run ruff format .
	uv run ruff check --fix .

lint: ## Check the lockfile, formatting, lint rules and the compose file (no fixes)
	uv lock --check
	uv run ruff format --check .
	uv run ruff check .
	$(COMPOSE_WITHOUT_SECRETS) config --quiet

typecheck: ## Type-check the source and tests
	uv run ty check

test: ## Run the unit tests (no services needed)
	uv run pytest

check: lint typecheck test ## Everything the pre-push hook runs

build: ## Build the investigator image
	docker build --tag incident-investigator:local .

# Two steps, because "up --wait" reports failure when a one-shot service exits, even with code 0.
up: .env ## Start the services, download the model if missing and check it runs on the GPU
	docker compose up -d --wait postgres ollama
	docker compose run --rm model-setup

down: ## Stop the services (their data is kept)
	$(COMPOSE_WITHOUT_SECRETS) down

logs: ## Follow the service logs
	$(COMPOSE_WITHOUT_SECRETS) logs -f

.env:
	@volumes=$$(docker volume ls --quiet) || exit 1; \
	if echo "$$volumes" | grep -qx $(POSTGRES_VOLUME); then \
		echo "The database exists but .env is missing, and PostgreSQL keeps its original password." >&2; \
		echo "Restore .env, or delete the database: make down && docker --context $(DOCKER_CONTEXT) volume rm $(POSTGRES_VOLUME)" >&2; \
		exit 1; \
	fi
	@umask 077; uv run python -c "import secrets; print('POSTGRES_PASSWORD=' + secrets.token_hex(24))" > $@
