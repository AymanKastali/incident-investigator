# Task 1, Foundation: design

Approved 2026-12-23. Parent: [incident investigator design](2026-12-23-incident-investigator-design.md).

## Goal

After this task, a fresh clone can be checked, built and started with documented commands, and every later task has a place to put its code, tests and services. The model answers from the GPU, and a machine where it cannot says so.

**Done when** every item under [Acceptance](#acceptance) has been run and passes.

**Not in this task:** the demo payment system (2), monitoring (3), database tables, migrations and Testcontainers (4), any agent code or Python model client (5), FastAPI (7). Their dependencies are added by the task that first uses them.

**Before building:** CUDA must work on the laptop (`cuInit` returns 0; it returned 999 on 2026-12-23). The first step is to run the model on the GPU in a container, because the rest depends on it. The pull request is not opened with GPU items unverified.

**It has failed if** Ollama runs on the CPU and nothing reports it, a check passes locally but is not run in CI, or the repository contains code that exists only to fill a folder.

## Layout

```
pyproject.toml  uv.lock  .python-version
Makefile
Dockerfile  .dockerignore
compose.yaml  .env.example
ollama/model-setup.sh
.pre-commit-config.yaml
.github/workflows/ci.yml
src/incident_investigator/   __init__.py  cli.py
tests/                       test_cli.py  test_model_setup.py
```

The repository root is the investigator. The demo payment system will be a separate uv project with its own lockfile and image, added by task 2, so the two cannot share code by accident.

## Python project

- Package `incident_investigator`, Python `>=3.14,<3.15`, built with `uv_build`, uv version pinned with `required-version`. All dependencies are pinned exactly and locked.
- The only runtime dependency is Typer. The only command is `incident-investigator --version`, which prints the installed package version. It gives the image a real entry point to run and test; task 6 adds the command that runs an investigation.
- Development dependencies: pytest, Ruff, ty, pre-commit.
- Ruff, ty and pytest settings follow the `doctrace` project: Ruff `select = ["ALL"]` with the same short ignore list, line length 100, ty over `src` and `tests`, pytest with strict markers, strict config and warnings as errors.

## Commands

A Makefile is the single list of commands; hooks and CI call it instead of repeating them. It exports `DOCKER_CONTEXT ?= default`, because Docker Desktop cannot give containers the GPU.

| Command | Does |
|---|---|
| `make install` | Installs from the lockfile and installs the git hooks |
| `make format` | Formats and fixes lint findings |
| `make check` | Lockfile, format, lint, Compose file, types, tests. Changes nothing |
| `make build` | Builds the investigator image |
| `make up` | Creates `.env` if missing, starts the services, downloads the model if missing, checks it runs on the GPU |
| `make down` | Stops the services and keeps their data |
| `make logs` | Follows the service logs |

## Git hooks and CI

**Hooks** (pre-commit): on commit, whitespace and file checks, Ruff fix and format, gitleaks, and the lockfile check. On push, `make check`.

**GitHub Actions**, on pull requests and pushes to `main`, as two parallel jobs:

1. `check`: `uv sync --locked`, `make check`, the commit hooks over all files, and gitleaks over the full git history. Gitleaks needs its own step because its hook only scans staged changes.
2. `image`: `make build`, then run the image with `--version` and confirm it does not run as root.

The workflow has read-only permissions, a timeout on each job, and actions pinned to a commit SHA. CI has no GPU, so it never starts Ollama; the GPU check is local only.

## Investigator image

Multi-stage. The builder starts from `python:3.14.11-slim-trixie`, takes the uv binary from the pinned uv image, and installs dependencies before the source so that layer is cached. The project is installed non-editable. The final stage uses the same Python image and receives only the virtual environment: no uv, source tree or development dependencies. It runs as a fixed non-root user, with `incident-investigator` as the entry point.

`.dockerignore` lists what is allowed in rather than what is kept out, so `.env` can never enter the build.

The image is not a Compose service yet, because it has nothing to keep running. Task 7 adds it.

## Compose services

Images are pinned by version and digest. All services drop every Linux capability and set `no-new-privileges`. No ports are published: services reach each other over the Compose network, and the laptop's own Ollama already holds port 11434.

| Service | Details |
|---|---|
| `postgres` | PostgreSQL 18.7, run as the `postgres` user. Volume at `/var/lib/postgresql`, the path version 18 expects. Healthcheck is `pg_isready` over TCP, so it does not pass during first-run setup |
| `ollama` | Ollama 0.40.25 with one NVIDIA GPU. `OLLAMA_CONTEXT_LENGTH=8192`, `OLLAMA_NO_CLOUD=1`. Models in a named volume. Healthcheck is `ollama list` |
| `model-setup` | Same image, runs once and exits. Waits for a healthy `ollama`, then prepares the model as described below |

`postgres` and `ollama` restart unless stopped.

**Password.** `compose.yaml` requires `POSTGRES_PASSWORD` and has no default. `make up` writes a random one to `.env`, which git ignores. An existing `.env` is never changed. If `.env` is missing but the database volume exists, `make up` stops and explains: PostgreSQL keeps the password it was created with, so a new one would look healthy and then fail at login. The user restores `.env` or deletes the volume themselves. `.env.example` documents the variable and is what `make check` uses to validate the Compose file.

**Model name.** `OLLAMA_MODEL` in the environment, defaulting to `qwen3.5:9b`.

### Model setup and the GPU check

`model-setup` stops at the first failure with a non-zero exit code:

1. Pull the model only if it is not in the volume, so later starts work offline and never change the model silently. Print its ID: the `qwen3.5:9b` tag can move, so a fresh clone may get a newer build. Task 13 records the ID next to its measurements.
2. Load the model with an empty prompt.
3. Read `ollama ps`. Unless it reports `100% GPU`, fail with a message that names the likely causes: CUDA not working on the host, the wrong Docker context, or another program using GPU memory.

`make up` first runs `docker compose up -d --wait postgres ollama`, then runs `model-setup` as its own step.

### What was tested for this design

Run on 2026-12-23 in a throwaway stack, using images already on the machine (Ollama 0.40.22, PostgreSQL 18.6):

- `docker compose up --wait` returns 1 when a one-shot service exits, even with code 0, unless another service depends on its completion. That is why `make up` has two steps. When task 7 adds a service that depends on `model-setup`, they can become one.
- PostgreSQL starts and becomes healthy as a non-root user with all capabilities dropped and a new named volume.
- Ollama starts and becomes healthy with all capabilities dropped.
- **Ollama can lose the GPU silently.** The container could run `nvidia-smi`, yet Ollama used the CPU and stayed healthy. The cause was the host: CUDA failed to initialise (`cuInit` returned 999) outside Docker too. A healthcheck or `nvidia-smi` would not have caught it, which is why step 3 checks the loaded model.

**Tested when it was built**, after a reboot fixed CUDA: the model runs at `100% GPU` in the container with all capabilities dropped, so none is added.

## Tests

- `test_cli.py`: `--version` prints the version from the package metadata and exits 0.
- `test_model_setup.py`: runs the model setup script against a fake `ollama`: download, no download, failed download, and every way the model can miss the GPU.
- The image is tested in CI as described above.
- Compose and the real GPU are verified by hand through the acceptance list, because CI has no GPU.

## Acceptance

1. `make install && make check` passes on a fresh clone.
2. Both CI jobs pass on the pull request.
3. The image prints its version and runs as a non-root user.
4. `make up` on a machine with no `.env` and no volumes ends with exit code 0, healthy services and the model at `100% GPU`.
5. A second `make up` does not download the model again and leaves `.env` unchanged.
6. With the GPU hidden from Ollama, `make up` fails and names the likely causes.
7. After `make down` and `make up`, the model and the database are still there.
8. `docker compose ps` shows no published ports, so nothing is reachable from the local network. The laptop itself can still reach container addresses, which is accepted.
9. With `.env` removed and the database volume present, `make up` stops with the explanation and creates nothing.

## Documents to update in the same pull request

- `README.md`: prerequisites (native Docker Engine, NVIDIA driver, NVIDIA Container Toolkit, uv, make, about 20 GB of free disk) and the commands to start.
- `CLAUDE.md`: replace "There is no code yet" with a Commands section, and add the silent CPU fallback to Gotchas.
- `docs/PROGRESS.md`: tick task 1.

## Calls made here

1. A Makefile, pre-commit and the Ruff rules are copied from `doctrace` for consistency.
2. The command line starts with `--version` only, instead of a command that checks the database and model.
3. No published ports, so reaching PostgreSQL from the laptop goes through `docker compose exec`.
4. The demo system will be a separate uv project in this repository, not part of a shared workspace.
5. `make up` treats a model that is only partly on the GPU as a failure, not a warning.
6. The model is downloaded only when missing, and its ID is printed, not enforced.
7. `make up` refuses to create a new password for an existing database.
