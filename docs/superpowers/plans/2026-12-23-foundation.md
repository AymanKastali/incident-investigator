# Foundation Implementation Plan

> **Changed after this plan was written:** CI was dropped from this task. Ignore the steps about `ci.yml` and waiting for CI.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or superpowers:subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. **This repo overrides both skills: no commits before Task 6, and no review before the PR is open.**

**Goal:** A fresh clone can be checked, built and started with documented commands, with the model proven to run on the GPU.

**Architecture:** One uv project at the root with a Typer command line, a Makefile that hooks and CI both call, and a Compose stack of PostgreSQL and Ollama. A one-shot `model-setup` service downloads the model and fails unless it is fully on the GPU.

**Tech Stack:** Python 3.14, uv, Typer, Ruff, ty, pytest, pre-commit, Docker Compose, PostgreSQL 18, Ollama, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-23-foundation-design.md`

## Global Constraints

- Python `>=3.14,<3.15`; `.python-version` is `3.14.11`. Every dependency is pinned with `==` and locked.
- Use the native Docker Engine: `--context default` for raw `docker` commands, `DOCKER_CONTEXT ?= default` in the Makefile.
- No published ports. Every service has `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]`.
- No code for later tasks: no FastAPI, database client, model client, migrations or Testcontainers.
- Run independent slow commands in parallel. Remove throwaway containers and volumes that this plan creates.

**Pins** (resolved 2026-12-23):

| What | Pin |
|---|---|
| Python image | `python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0` |
| uv image | `ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f` |
| PostgreSQL | `postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579` |
| Ollama | `ollama/ollama:0.40.25@sha256:d77166071334b4e4f1047054cbf9492e444b2d34dcd4b4dea571ef3aeeed896d` |
| gitleaks image | `ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f` |
| `actions/checkout` | `3d3c42e5aac5ba805825da76410c181273ba90b1` (v7.0.1) |
| `astral-sh/setup-uv` | `36300bab3f61b84e19f32b6bd26b7897f3c7e951` (v10.4.2) |
| Python packages | `typer==0.29.5`, `pytest==9.2.0`, `ruff==0.17.8`, `ty==1.5.0`, `pre-commit==4.7.0`, `uv_build==0.14.0` |

## Review Focus

1. Docker is stopped when `make up` creates `.env`: it must fail and write nothing, not assume there is no database. (Task 4, step 6)
2. The model is split between CPU and GPU, such as `40%/60% CPU/GPU`: setup must fail. (Task 4, step 1)
3. Another model is at `100% GPU` while ours is not: setup must fail. (Task 4, step 1)
4. The download fails part way or the registry is unreachable: setup must stop with a non-zero code, not go on to load. (Task 4, step 1)
5. `POSTGRES_PASSWORD` is present but empty: Compose must refuse to start. (Task 4, step 6)

## Files

| File | Responsibility |
|---|---|
| `pyproject.toml`, `uv.lock`, `.python-version` | Project, dependencies, tool settings |
| `src/incident_investigator/__init__.py`, `cli.py` | Package and command line |
| `Makefile` | The single list of commands |
| `.pre-commit-config.yaml` | Git hooks |
| `Dockerfile`, `.dockerignore` | Investigator image |
| `compose.yaml`, `.env.example` | PostgreSQL, Ollama, model setup |
| `ollama/model-setup.sh` | Download, load and GPU check |
| `.github/workflows/ci.yml` | CI |
| `tests/test_cli.py`, `tests/test_model_setup.py` | Tests |

---

### Task 1: Prove the GPU works in a container

Nothing is written to the repository except the branch. **If this task fails, stop and report.**

**Produces:** the list of capabilities Ollama needs, expected to be none.

- [ ] **Step 1: Check CUDA on the host**

Run: `python3 -c "import ctypes; print(ctypes.CDLL('libcuda.so.1').cuInit(0))"`
Expected: `0`. It printed `999` when this plan was written. If it still does, ask the user to reboot; do not reload drivers yourself.

- [ ] **Step 2: Create the branch**

Run: `git switch main && git pull && git switch -c feat/foundation`
Expected: the uncommitted spec, plan and `CLAUDE.md` edit come along.

- [ ] **Step 3: Run the model with all capabilities dropped**

First confirm `ollama ps` on the host lists no model. Start a container named `ii-gpu-trial` from the pinned Ollama image with `--gpus all --cap-drop ALL --security-opt no-new-privileges:true -e OLLAMA_CONTEXT_LENGTH=8192 -v ii-gpu-trial:/root/.ollama`. Inside it run `ollama pull qwen3.5:9b` (6.6 GB, run it in the background), `ollama run qwen3.5:9b ""`, then `ollama ps`.
Expected: the `qwen3.5:9b` row shows `100% GPU` and context `8192`.

If it shows CPU while step 1 printed `0`, repeat without `--cap-drop ALL`. If that works, find the one capability needed and add only that to `compose.yaml` in Task 4 with a comment saying why.

- [ ] **Step 4: Remove the trial container and the `ii-gpu-trial` volume**

---

### Task 2: Python project, commands and hooks

**Files:** Create `pyproject.toml`, `.python-version`, `uv.lock`, `src/incident_investigator/__init__.py` (empty), `src/incident_investigator/cli.py`, `Makefile`, `.pre-commit-config.yaml`, `tests/test_cli.py`

**Produces:** `incident_investigator.cli:app` (a `typer.Typer`), the console script `incident-investigator`, and make targets `install`, `format`, `check`, `lint`, `typecheck`, `test`.

- [ ] **Step 1: Write `pyproject.toml` and lock it**

Copy the `[tool.*]` sections from `/home/qas/Documents/me/doctrace/pyproject.toml`, with these differences:
- Name `incident-investigator`, version `0.1.0`, classifier `Private :: Do Not Upload`, script `incident-investigator = "incident_investigator.cli:app"`.
- `known-first-party = ["incident_investigator"]`.
- Drop the PyTorch index and sources, and the Pydantic `flake8-type-checking` section.
- In the `tests/**` ignores, drop `ARG` and add `S603` (tests run our own script).

Run: `uv lock && uv sync --locked`
Expected: exit 0.

- [ ] **Step 2: Write the failing test**

```python
from importlib.metadata import version

from typer.testing import CliRunner

from incident_investigator.cli import app


def test_version_option_prints_the_installed_version():
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("incident-investigator")
```

Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL, `incident_investigator.cli` not found.

- [ ] **Step 3: Implement `cli.py`**

`app = typer.Typer(no_args_is_help=True)` with one `@app.callback()` that takes an eager `--version` option. Its callback, `print_version(requested: bool) -> None`, prints the version from package metadata and raises `typer.Exit`. Follow Ruff if it asks for a keyword-only argument.

Run: `uv run pytest tests/test_cli.py -v && uv run incident-investigator --version`
Expected: PASS, then `0.1.0`.

- [ ] **Step 4: Write the `Makefile`**

Follow doctrace's style: `help` as the default goal built from `##` comments, all targets `.PHONY`, `export DOCKER_CONTEXT ?= default` with a comment that Docker Desktop cannot give containers the GPU. Targets now:
- `install`: `uv sync --locked`, then `uv run pre-commit install`
- `format`: `uv run ruff format .`, `uv run ruff check --fix .`
- `lint`: `uv lock --check`, `uv run ruff format --check .`, `uv run ruff check .`
- `typecheck`: `uv run ty check`
- `test`: `uv run pytest`
- `check`: `lint typecheck test`

- [ ] **Step 5: Write `.pre-commit-config.yaml`**

Copy doctrace's file unchanged; the hooks and versions match the spec.

- [ ] **Step 6: Verify**

Run: `make install && make check && git add -AN && uv run pre-commit run --all-files`
Expected: all pass. `git add -AN` makes new files visible to the hooks without staging their content. If a hook fixes a file, run it again.

---

### Task 3: Investigator image

**Files:** Create `Dockerfile`, `.dockerignore`; modify `Makefile`

**Consumes:** the console script from Task 2.
**Produces:** image `incident-investigator:local`, target `make build`.

- [ ] **Step 1: Write `.dockerignore`**

```
*
!pyproject.toml
!uv.lock
!src
**/__pycache__
```

- [ ] **Step 2: Write the `Dockerfile`**

Two stages, both from the pinned Python image, both with `WORKDIR /app`.
- `builder`: copy `/uv` from the pinned uv image. Set `UV_PYTHON_DOWNLOADS=0`, `UV_LINK_MODE=copy`, `UV_COMPILE_BYTECODE=1`. Copy `pyproject.toml` and `uv.lock`, run `uv sync --locked --no-dev --no-install-project`, copy `src`, then run `uv sync --locked --no-dev --no-editable`.
- Final: create user and group `investigator` with ID `10001` and no login shell. Copy only `/app/.venv` from the builder, owned by root so the process cannot change its own code. Set `PATH` to include `/app/.venv/bin` and `PYTHONUNBUFFERED=1`. `USER 10001:10001`, `ENTRYPOINT ["incident-investigator"]`.

- [ ] **Step 3: Add `build` to the Makefile**

`docker build --tag incident-investigator:local .`

- [ ] **Step 4: Verify**

```bash
make build
docker --context default run --rm incident-investigator:local --version
docker --context default run --rm --entrypoint id incident-investigator:local -u
docker --context default run --rm --entrypoint sh incident-investigator:local -c 'ls -A /app; command -v uv pytest ruff || echo "no dev tools"'
```

Expected: `0.1.0`; `10001`; only `.venv` in `/app`, then `no dev tools`.

---

### Task 4: Compose stack and GPU check

**Files:** Create `compose.yaml`, `.env.example`, `ollama/model-setup.sh` (executable), `tests/test_model_setup.py`; modify `Makefile`

**Produces:** services `postgres`, `ollama`, `model-setup`; volumes `postgres_data`, `ollama_models`; targets `up`, `down`, `logs`.

- [ ] **Step 1: Write the failing tests for `ollama/model-setup.sh`**

The tests run the script with a fake `ollama` executable first on `PATH` and `OLLAMA_MODEL=qwen3.5:9b`. The fake appends its arguments to a log file and is configured by a fixture: whether `show` succeeds, whether `pull` succeeds, and what `ps` prints. `list` prints a row with ID `56671c2ab938`.

| Test | Setup | Assertions |
|---|---|---|
| `test_downloads_a_missing_model` | `show` fails, `ps` at `100% GPU` | exit 0; log contains `pull qwen3.5:9b` |
| `test_keeps_a_model_that_is_already_present` | `show` succeeds, `ps` at `100% GPU` | exit 0; no `pull` in the log; `56671c2ab938` in stdout |
| `test_stops_when_the_download_fails` | `show` and `pull` fail | exit not 0; no `run` in the log |
| `test_fails_unless_the_model_is_fully_on_the_gpu` | `ps` parametrized: `100% CPU`; `40%/60% CPU/GPU`; empty; only `other:1b` at `100% GPU` | exit not 0; stderr contains `CUDA`, `Docker context` and `GPU memory` |

Rows use the real column layout: `qwen3.5:9b    56671c2ab938    6.5 GB    100% GPU    8192    4 minutes from now`.

Run: `uv run pytest tests/test_model_setup.py -v`
Expected: FAIL, script not found.

- [ ] **Step 2: Implement `ollama/model-setup.sh`**

POSIX `sh` with `set -eu`, requiring `OLLAMA_MODEL`. In order: `ollama show` to test presence, `ollama pull` if absent, print the model's `ollama list` row, `ollama run "$OLLAMA_MODEL" ""` with stdin from `/dev/null`, then check that the `ollama ps` row starting with the model name contains `100% GPU`. Match the name as fixed text, because it contains dots. On failure, print to stderr what `ollama ps` showed and the three likely causes from the spec.

Run: `uv run pytest tests/test_model_setup.py -v`
Expected: PASS.

- [ ] **Step 3: Write `compose.yaml` and `.env.example`**

Top-level `name: incident-investigator`, so volume names do not depend on the folder. Beyond the global constraints:

- `postgres`: `user: postgres`; `POSTGRES_USER` and `POSTGRES_DB` are `investigator`; `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?run make up to create .env}`; `postgres_data:/var/lib/postgresql`; healthcheck `pg_isready -h 127.0.0.1 -U investigator`; `restart: unless-stopped`.
- `ollama`: `OLLAMA_CONTEXT_LENGTH: "8192"`, `OLLAMA_NO_CLOUD: "1"`; `ollama_models:/root/.ollama`; healthcheck `ollama list`; one NVIDIA GPU through `deploy.resources.reservations.devices`; `restart: unless-stopped`.
- `model-setup`: same image through a YAML anchor; `OLLAMA_HOST: ollama:11434`; `OLLAMA_MODEL: ${OLLAMA_MODEL:-qwen3.5:9b}`; `./ollama/model-setup.sh` mounted read-only as the entrypoint; depends on `ollama` being healthy; `restart: "no"`.

Healthchecks: interval 5s, timeout 3s, retries 5, start period 30s.

`.env.example` has `POSTGRES_PASSWORD=replace-me` and a commented `OLLAMA_MODEL=qwen3.5:9b`, each with one line of explanation.

- [ ] **Step 4: Add the Makefile targets**

- `lint` also runs `docker compose --env-file .env.example config --quiet`.
- `up` depends on `.env`, then runs `docker compose up -d --wait postgres ollama` and `docker compose run --rm model-setup`. Comment why it is two steps: `--wait` reports failure when a one-shot service exits.
- `down`: `docker compose down`. `logs`: `docker compose logs -f`.
- `.env` is a real file target, so it only runs when the file is missing:

```make
.DELETE_ON_ERROR:

.env:
	@volumes=$$(docker volume ls --quiet) || exit 1; \
	if echo "$$volumes" | grep -qx incident-investigator_postgres_data; then \
		echo "The database exists but .env is missing, and PostgreSQL keeps its original password." >&2; \
		echo "Restore .env, or delete the database: docker --context $(DOCKER_CONTEXT) volume rm incident-investigator_postgres_data" >&2; \
		exit 1; \
	fi
	@umask 077; uv run python -c "import secrets; print('POSTGRES_PASSWORD=' + secrets.token_hex(24))" > $@
```

- [ ] **Step 5: Start it**

Run `make up` in the background; the first run downloads 6.6 GB.
Expected: exit 0, `postgres` and `ollama` healthy, `100% GPU`, and `.env` readable only by its owner.

- [ ] **Step 6: Check the failure cases**

| Case | How | Expected |
|---|---|---|
| Docker unreachable | Move `.env` aside, `make .env DOCKER_CONTEXT=missing` | Fails, no `.env` written |
| `.env` missing, database present | `.env` still aside, `make up` | Fails with the explanation, no `.env` written. Restore `.env` |
| Empty password | `POSTGRES_PASSWORD= docker --context default compose config --quiet` | Fails, naming `POSTGRES_PASSWORD` |
| No GPU | Scratchpad override file with `services.ollama.deploy: !reset null`, then `COMPOSE_FILE=compose.yaml:<override> make up` | Fails with the three likely causes. Run `make up` again to restore |

---

### Task 5: CI and documents

**Files:** Create `.github/workflows/ci.yml`; modify `README.md`, `CLAUDE.md`, `docs/PROGRESS.md`

**Consumes:** `make check`, `make build`, image `incident-investigator:local`.

- [ ] **Step 1: Write `ci.yml`**

Runs on `pull_request` and pushes to `main`. `permissions: contents: read`. Concurrency cancels older runs of the same pull request. Both jobs run on `ubuntu-24.04` with `timeout-minutes: 10`; checkout uses `persist-credentials: false`.
- `check`: checkout with `fetch-depth: 0`, setup-uv (it reads `required-version`), `uv sync --locked`, `make check`, `uv run pre-commit run --all-files`, then the pinned gitleaks image over the history: `docker run --rm -v "$PWD:/repo:ro" <image> git /repo`.
- `image`: checkout, `make build`, run `--version`, and fail if `id -u` inside the image prints `0`.

- [ ] **Step 2: Run the gitleaks command locally**

Expected: `no leaks found` and a commit count above 0. A count of 0 or a "dubious ownership" error means it scanned nothing; fix that before relying on it.

- [ ] **Step 3: Update the documents**

- `README.md`: prerequisites and commands from the spec, how to use another model through `OLLAMA_MODEL`, and what to do when the GPU check fails. State that only the foundation exists so far. Claim no results.
- `CLAUDE.md`: replace the "There is no code yet" paragraph with a Commands section listing the make targets that were run. Add to Gotchas: Ollama falls back to the CPU silently and still reports healthy; `make up` checks for it; test the host with `cuInit`, which must return 0.
- `docs/PROGRESS.md`: tick task 1.

Run: `make check && uv run pre-commit run --all-files`
Expected: all pass.

---

### Task 6: Acceptance and pull request

- [ ] **Step 1: Run the acceptance list**

Run the spec's items not already proven by Tasks 3 and 4, and note each result for the PR:
- Item 4: `docker --context default compose down --volumes`, move `.env` aside, then `make up`. These volumes were created by this plan and hold only the model and an empty database. This downloads the model again.
- Items 5 and 7: compare the checksum of `.env` before and after. Create a table through `docker compose exec postgres psql -U investigator`, run `make down && make up`, and confirm there was no download and the table is still there. Drop the table.
- Item 8: `docker --context default compose ps` shows no `->` in the ports column.

- [ ] **Step 2: Commit**

Three commits, each ending with the attribution line the session gives:
1. `docs: add foundation spec and plan` (spec, plan, after-merge rule in `CLAUDE.md`)
2. `feat: add Python project, image and Compose stack` (code, configuration, tests)
3. `ci: add checks and image build` (workflow, README, remaining `CLAUDE.md` edits, `PROGRESS.md`)

- [ ] **Step 3: Check a fresh clone**

Clone the branch into the scratchpad and run `make install && make check` there. This is acceptance item 1. Expected: passes. Delete the clone.

- [ ] **Step 4: Push and open the pull request**

The description lists what was added and the result of each acceptance item.

- [ ] **Step 5: Review**

Run `/clean-code:review <pr> --fix`, rerun `make check` and any affected acceptance item, then commit all fixes as one commit and push. No findings means no commit.

- [ ] **Step 6: Wait for CI, report the PR link, and stop**

Do not merge until the user says to. After the merge: switch to `main`, pull, and delete `feat/foundation` locally and on the remote.
