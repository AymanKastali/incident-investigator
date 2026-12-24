# Demo Payment System Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or superpowers:subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. **This repo overrides both skills: no commits before Task 8, and no review before the PR is open.** Load the `clean-code` skill before writing production code.

**Goal:** A small payment system under constant traffic whose provider can be broken and restored with one command each.

**Architecture:** A separate uv project in `demo/` builds one image. Each service is a command of that image: checkout calls payments, payments calls the provider, and traffic calls checkout. Checkout stores orders in the demo's own PostgreSQL. A marker file inside the provider container turns the outage on.

**Tech Stack:** Python 3.14, FastAPI, uvicorn, Pydantic, httpx2, psycopg 3, Typer, structlog, pytest, Testcontainers, Docker Compose, PostgreSQL 18.

**Spec:** `docs/superpowers/specs/2026-12-24-demo-payment-system-design.md`

## Global Constraints

- The demo and the investigator share no code. Nothing under `demo/` imports `incident_investigator`, or the reverse.
- Python `>=3.14,<3.15`. Every dependency is pinned with `==` and locked. Images are pinned by digest.
- No published ports. Every service has the `*hardening` settings, a healthcheck and `restart: unless-stopped`.
- Timeouts: payments to provider 2 s, checkout to payments 5 s, traffic to checkout 10 s. An outage holds a charge for 30 s. Traffic sends 2 orders a second.
- Never log request bodies, passwords or connection strings.
- No code for later tasks: no metrics endpoint, no log collection, no read-only database user.
- Never delete the `postgres_data` or `ollama_models` volumes. Stop only containers this plan starts.

**Pins** (resolved and run together on 2026-12-24):

| What | Pin |
|---|---|
| Runtime | `fastapi==0.168.4`, `uvicorn==0.58.0`, `pydantic==2.14.4`, `httpx2==2.18.2`, `psycopg[binary]==3.3.11`, `psycopg-pool==3.3.4`, `typer==0.29.5`, `structlog==26.1.0` |
| Development | `pytest==9.2.0`, `ty==1.5.0`, `testcontainers==4.16.0` |
| Python, uv and PostgreSQL images | The same tags and digests as the root `Dockerfile` and `compose.yaml` |

**Learned from a trial of these versions:**

- Use `httpx2`, not `httpx`: the test client warns on `httpx`, and warnings are errors here.
- Import `PostgresContainer` from `testcontainers.community.postgres`; the old path is deprecated.
- Testcontainers ignores `DOCKER_CONTEXT` and reads `DOCKER_HOST`. On this laptop it otherwise picks Docker Desktop.
- Async tests need no extra plugin: anyio provides `@pytest.mark.anyio`. Add an `anyio_backend` fixture that returns `"asyncio"`.

## Review Focus

1. The database is down: checkout's `/health` answers 503 within 3 seconds instead of hanging. (Task 4)
2. An amount is zero, negative, a fraction, text, or too large for the column: 422, never a 500. (Tasks 2, 3 and 4)
3. `make down` during an outage, with about 60 charges held: finishes without waiting for them. (Task 7)
4. `make record-deploy` without a version: refused, and no row is stored. (Task 6)
5. Breaking or restoring the provider twice: succeeds, and the original start time is kept. (Tasks 2 and 6)

## Files

| File | Responsibility |
|---|---|
| `demo/pyproject.toml`, `uv.lock`, `.python-version` | Project, dependencies, tool settings |
| `demo/schema.sql` | Tables `orders` and `deploys` |
| `demo/src/payment_demo/logs.py` | JSON logging for every service |
| `.../amounts.py` | The validated amount type used by all three APIs |
| `.../outage.py`, `provider.py` | The marker file; the fake provider's API |
| `.../payments.py` | Payments API |
| `.../orders.py`, `checkout.py` | Order queries; checkout API |
| `.../deploys.py` | Recording a deploy |
| `.../traffic.py` | Traffic generator |
| `.../cli.py` | One command per service, plus break, restore and record-deploy |
| `demo/Dockerfile`, `.dockerignore` | Demo image |
| `demo/tests/` | One test file per module, `conftest.py` for shared fixtures |
| `compose.yaml`, `.env.example`, `Makefile`, `pyproject.toml`, `.pre-commit-config.yaml` | Modified to include the demo |

---

### Task 1: Demo project, checks and logging

**Files:** Create `demo/pyproject.toml`, `demo/.python-version`, `demo/uv.lock`, `demo/src/payment_demo/__init__.py` (empty), `demo/src/payment_demo/logs.py`, `demo/tests/test_logs.py`, `demo/tests/conftest.py`. Modify `pyproject.toml`, `Makefile`, `.pre-commit-config.yaml`.

**Produces:** `configure_logging(service: str) -> None`. After it, both `structlog.get_logger()` and standard `logging` write one JSON object per line to stdout.

- [ ] **Step 1: Create the project**

`demo/pyproject.toml`: name `payment-demo`, version `0.1.0`, script `payment-demo = "payment_demo.cli:app"`, the pins above. Copy the classifier, `[build-system]`, `[tool.uv]`, `[tool.ty.src]` and `[tool.pytest]` from the root file. For Ruff:

```toml
[tool.ruff]
extend = "../pyproject.toml"

[tool.ruff.lint.isort]
known-first-party = ["payment_demo"]
```

In the root `pyproject.toml`, change the per-file ignore `"tests/**"` to `"**/tests/**"`.

Run: `uv lock --directory demo && uv sync --locked --directory demo`
Expected: exit 0.

- [ ] **Step 2: Add the demo to the commands and hooks**

- `install`: also `uv sync --locked --directory demo`.
- `lint`: also `uv lock --check --directory demo`. The root Ruff commands already cover `demo/`.
- `typecheck`: also `uv run --directory demo ty check`.
- `test`: also the line below. Change its help text to say it needs a running Docker Engine.

```make
	DOCKER_HOST=$$(docker context inspect $(DOCKER_CONTEXT) --format '{{.Endpoints.docker.Host}}') uv run --directory demo pytest
```

- `.pre-commit-config.yaml`: a second local lockfile hook, `uv lock --check --directory demo`, for `^demo/(pyproject\.toml|uv\.lock)$`.

- [ ] **Step 3: Write the failing tests** in `test_logs.py`, reading stdout with `capsys`

| Test | Assertions |
|---|---|
| `test_events_are_json_with_time_level_and_service` | After `configure_logging("checkout")` and `info("order paid", order_id="1")`, the line parses to `event`, `level == "info"`, `service == "checkout"`, `order_id == "1"` and a UTC ISO `timestamp` |
| `test_library_logs_use_the_same_format` | `logging.getLogger("uvicorn.error").error("x")` gives JSON with `service` and `level` |
| `test_exceptions_stay_on_one_line` | Logging an exception gives one line with the traceback in `exception` |
| `test_http_client_request_logs_are_silenced` | `logging.getLogger("httpx2").info("x")` prints nothing |

`conftest.py` gets the `anyio_backend` fixture, and an autouse fixture that restores the root logger's handlers and level and calls `structlog.reset_defaults()` after each test.

Run: `uv run --directory demo pytest tests/test_logs.py`
Expected: FAIL, `payment_demo.logs` not found.

- [ ] **Step 4: Implement `logs.py`**

Use structlog's documented `ProcessorFormatter` setup: one stdout handler on the root logger, the same processors for structlog and for `foreign_pre_chain`, `JSONRenderer` last. Format exceptions with `format_exc_info`, not `dict_tracebacks`, which would log local variables. Set the `httpx2` logger to `WARNING`.

Run: `make check`
Expected: all pass, for both projects.

---

### Task 2: Provider and its outage

**Files:** Create `amounts.py`, `outage.py`, `provider.py`, `tests/test_outage.py`, `tests/test_provider.py`

**Produces:**
- `amounts.AmountCents`: an annotated strict `int`, greater than 0 and at most 1,000,000.
- `outage.Outage(marker: Path)` with `start() -> None`, `end() -> None` and `started_at() -> datetime | None` (UTC).
- `provider.create_app(outage: Outage, hold_seconds: float = 30) -> FastAPI`
- `POST /charges` with `{"order_id": UUID, "amount_cents": int}`: 200 `{"status": "accepted"}`, or 503 after the hold. `GET /status` and `GET /health`.

- [ ] **Step 1: Write the failing outage tests**

`test_no_outage_by_default` (`started_at()` is None), `test_started_outage_has_a_start_time` (within a second of now, and timezone-aware), `test_starting_twice_keeps_the_first_start_time` (set the marker's time to an hour ago with `os.utime` between the two starts), `test_ended_outage_is_over`, `test_ending_twice_is_harmless`.

Run: `uv run --directory demo pytest tests/test_outage.py`. Expected: FAIL, module not found.

- [ ] **Step 2: Implement `Outage`**

The marker's modification time is the start time. Create it exclusively, so a second start changes nothing. A marker deleted between check and read counts as no outage. Run the tests. Expected: PASS.

- [ ] **Step 3: Write the failing provider tests**

| Test | Assertions |
|---|---|
| `test_accepts_a_charge_when_healthy` | 200, `{"status": "accepted"}` |
| `test_rejects_an_invalid_amount` | Parametrized `0`, `-1`, `1.5`, `"5"`, `1_000_001`: 422 |
| `test_status_page_when_healthy` | `{"status": "operational", "message": "All systems are operational.", "since": None}` |
| `test_status_page_during_an_outage` | `major_outage`, `Charge requests are not being processed.`, and `since` equal to the outage start |
| `test_charge_is_held_then_refused_during_an_outage` | With `hold_seconds=0.2`: takes at least 0.2 s, then 503 |
| `test_status_page_answers_while_a_charge_is_held` | Async, over `httpx2.ASGITransport`, `hold_seconds=1`: with a charge pending, `/status` answers in under 0.5 s |

Run them. Expected: FAIL.

- [ ] **Step 4: Implement `provider.py`**

All handlers are `async` and hold with `asyncio.sleep`. The provider logs nothing about the outage.

Run: `uv run --directory demo pytest`. Expected: PASS.

---

### Task 3: Payments

**Files:** Create `payments.py`, `tests/test_payments.py`

**Consumes:** `AmountCents`; the provider's `POST /charges`.
**Produces:**
- `payments.create_app(provider: httpx2.AsyncClient) -> FastAPI`. The app closes the client when it shuts down. The caller sets the client's base URL and timeout.
- `POST /payments` with `{"order_id": UUID, "amount_cents": int}`: 200 `{"status": "succeeded"}`, or 502 `{"detail": "payment failed"}`. `GET /health`.

- [ ] **Step 1: Write the failing tests**, with the provider faked by `httpx2.MockTransport` and logs captured by `structlog.testing.capture_logs`

| Provider | Answer | One log entry, with `order_id` and `duration_ms` |
|---|---|---|
| 200 | 200 | info, `payment succeeded` |
| Raises `ReadTimeout` | 502 | error, `provider did not respond` |
| Raises `ConnectError` | 502 | error, `provider could not be reached` |
| 500, 404 or 302 | 502 | error, `provider returned an error`, with `status_code` |

Also `test_sends_the_order_and_amount_to_the_provider`, `test_rejects_an_invalid_amount` (the values from Task 2; the provider is not called) and `test_health_does_not_call_the_provider`.

Run: `uv run --directory demo pytest tests/test_payments.py`. Expected: FAIL.

- [ ] **Step 2: Implement `payments.py`.** Run the tests. Expected: PASS.

---

### Task 4: Checkout, orders and deploys

**Files:** Create `demo/schema.sql`, `orders.py`, `deploys.py`, `checkout.py`, `tests/test_deploys.py`, `tests/test_checkout.py`; modify `tests/conftest.py`

**Consumes:** `AmountCents`; payments' `POST /payments`.
**Produces:**
- `orders.create_order(connection: AsyncConnection, amount_cents: int) -> UUID`
- `orders.finish_order(connection: AsyncConnection, order_id: UUID, status: Literal["paid", "failed"]) -> None`
- `deploys.DeployedService`: a `StrEnum` of `checkout` and `payments`
- `deploys.record_deploy(connection: Connection, service: DeployedService, version: str) -> None`; raises `ValueError` for a blank version
- `checkout.create_app(conninfo: str, payments: httpx2.AsyncClient) -> FastAPI`. Owns the connection pool, and closes both when it shuts down.
- `POST /orders` with `{"amount_cents": int}`: 201 `{"order_id": UUID, "status": "paid"}`, or 503 `{"detail": "payment failed"}`. `GET /health`: 200, or 503 when the database does not answer.

- [ ] **Step 1: Write `schema.sql`**

```sql
CREATE TABLE orders (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    amount_cents integer NOT NULL CHECK (amount_cents > 0),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'paid', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE deploys (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service text NOT NULL CHECK (service IN ('checkout', 'payments')),
    version text NOT NULL CHECK (version <> ''),
    deployed_at timestamptz NOT NULL DEFAULT now()
);
```

- [ ] **Step 2: Add the database fixtures**

`conninfo`, session scope: `PostgresContainer(<pinned image>, driver=None)` with `schema.sql` mounted read-only at `/docker-entrypoint-initdb.d/schema.sql`. `database`, function scope: a `psycopg` connection with autocommit that empties both tables first.

- [ ] **Step 3: Write the failing tests**

| Test | Assertions |
|---|---|
| `test_records_a_deploy_with_the_current_time` | One row with the service, version and a time within 5 s of now |
| `test_refuses_a_blank_version` | `""` and `" "`: `ValueError`, and no row |
| `test_paid_order` | 201; the row is `paid` with the right amount; one info log `order paid` with `order_id` and `duration_ms` |
| `test_order_fails_when_payments_fails` | Parametrized 502, `ReadTimeout`, `ConnectError`: 503; the row is `failed`; one error log `order failed` with the error's type name |
| `test_order_is_pending_while_payment_is_in_progress` | The fake payments handler reads the row on its own connection and sees `pending`. This also proves no transaction is open during the call |
| `test_rejects_an_invalid_amount` | The values from Task 2: 422, no row, payments not called |
| `test_health_when_the_database_answers` | 200; payments not called |
| `test_health_when_the_database_is_down` | `conninfo` pointing at port 1: 503 in under 3 s |

Run: `make test`. Expected: the new tests FAIL.

- [ ] **Step 4: Implement the three modules**

`AsyncConnectionPool` with `open=False`, `timeout=2` and `check=AsyncConnectionPool.check_connection`, opened in the app's lifespan. Take a connection to create the order, give it back, call payments, then take one again to finish the order.

Run: `make check`. Expected: PASS.

---

### Task 5: Traffic

**Files:** Create `traffic.py`, `tests/test_traffic.py`

**Consumes:** checkout's `POST /orders`.
**Produces:** `async send_orders(checkout: httpx2.AsyncClient, heartbeat_file: Path, interval_seconds: float = 0.5) -> None`. Runs until cancelled.

- [ ] **Step 1: Write the failing async tests**, stopping the loop with `asyncio.timeout`

| Test | Assertions |
|---|---|
| `test_keeps_its_rate_when_checkout_is_slow` | Checkout never answers, interval 0.05 s, run 0.5 s: at least 7 orders were started |
| `test_carries_on_when_checkout_is_down` | `ConnectError` every time: more than one order sent, each logged as an error `order was not placed` |
| `test_carries_on_when_an_order_fails` | 503 every time: the same |
| `test_sends_valid_amounts` | Every amount is a whole number from 1 to 1,000,000 |
| `test_updates_the_heartbeat_file` | The file exists after the run |

Run: `uv run --directory demo pytest tests/test_traffic.py`. Expected: FAIL.

- [ ] **Step 2: Implement `traffic.py`**

An `asyncio.TaskGroup` starts one task per order. Each order's start is computed from the loop's start time, so delays do not add up. A failed order is caught inside its own task, because an error that escapes would cancel the group.

Run the tests. Expected: PASS.

---

### Task 6: Command line, image and Compose

**Files:** Create `cli.py`, `tests/test_cli.py`, `demo/Dockerfile`, `demo/.dockerignore`; modify `compose.yaml`, `.env.example`, `Makefile`

**Consumes:** every `create_app`, `Outage`, `record_deploy`, `send_orders`, `configure_logging`.
**Produces:** commands `checkout`, `payments`, `provider`, `traffic`, `break-provider`, `restore-provider`, `record-deploy SERVICE VERSION`; make targets `break-provider`, `restore-provider`, `record-deploy`.

- [ ] **Step 1: Write the failing tests** with `CliRunner`

`test_break_and_restore_the_provider`, `test_breaking_twice_succeeds`, `test_records_a_deploy`, `test_refuses_an_unknown_service` and `test_refuses_a_blank_version` (both: exit code 2, no row).

Run: `make test`. Expected: the new tests FAIL.

- [ ] **Step 2: Implement `cli.py`**

- Settings are Typer options read from the environment, all required: `PAYMENTS_URL`, `PROVIDER_URL`, `CHECKOUT_URL`, `OUTAGE_MARKER`, `HEARTBEAT_FILE`.
- The database uses the standard `PG*` variables, so commands pass an empty `conninfo`. Tests set the same variables.
- HTTP services listen on `0.0.0.0:8000` through `uvicorn.run(..., log_config=None, access_log=False, timeout_graceful_shutdown=5)`.
- This file sets the client timeouts from Global Constraints.

Run: `make check`. Expected: PASS.

- [ ] **Step 3: Write the image**

Copy the root `Dockerfile` and `.dockerignore`, with user and group `demo`, ID `10001`, and entry point `payment-demo`.

- [ ] **Step 4: Add the services to `compose.yaml`**

A shared `x-demo-service` block: `*hardening`, `build: ./demo`, `image: payment-demo:local`, `init: true`, `restart: unless-stopped`, and `json-file` logging with `max-size: 10m` and `max-file: "3"`.

| Service | Beyond the shared block |
|---|---|
| `demo-postgres` | Like `postgres`, with user and database `demo`, `DEMO_POSTGRES_PASSWORD` (required, with a message that says to add it to `.env`), volume `demo_postgres_data`, and `./demo/schema.sql` mounted read-only in `/docker-entrypoint-initdb.d/`. Uses the same log limits, not the shared block |
| `provider` | `OUTAGE_MARKER: /run/outage/started`; `tmpfs: /run/outage:uid=10001,gid=10001,mode=0700` |
| `payments` | `PROVIDER_URL: http://provider:8000` |
| `checkout` | `PAYMENTS_URL: http://payments:8000` and the `PG*` variables; waits for a healthy `demo-postgres` |
| `traffic` | `CHECKOUT_URL: http://checkout:8000`, `HEARTBEAT_FILE: /tmp/last-order`; waits for healthy `checkout`, `payments` and `provider` |

The HTTP services share a healthcheck that opens `http://127.0.0.1:8000/health` with Python's `urllib`, because the image has no curl. Traffic's is `find /tmp/last-order -newermt '-10 seconds' | grep -q .`.

- [ ] **Step 5: Update the `Makefile` and `.env.example`**

- `up`: add `--build` and the five services to the existing `docker compose up` line.
- The three new targets run `$(COMPOSE_WITHOUT_SECRETS) exec -T <service> payment-demo <command>`. `record-deploy` runs in `checkout`, the only service with database settings, and passes `"$(SERVICE)" "$(VERSION)"`.
- `.env`: refuse when either database volume exists, name the one found in the message, and write both passwords.
- `.env.example`: add `DEMO_POSTGRES_PASSWORD=replace-me` with one line of explanation.

- [ ] **Step 6: Start it**

Run `make up` before touching the laptop's `.env`. Expected: it stops and names `DEMO_POSTGRES_PASSWORD`. Then append a random value for it, leaving the existing line alone, and run `make up` again.
Expected: exit 0 and every service healthy.

---

### Task 7: Acceptance and documents

- [ ] **Step 1: Update the documents**

- `README.md`: the status paragraph, what the demo is, its three commands, that checks need Docker, and the new `.env` line for existing clones.
- `CLAUDE.md`: the new commands; that `make check` needs a running Docker Engine; and the gotcha that Testcontainers ignores `DOCKER_CONTEXT`.
- `docs/PROGRESS.md`: tick task 2.

- [ ] **Step 2: Run the acceptance list** and note each result for the PR. Item 1's fresh clone waits for Task 8.

| Items | How |
|---|---|
| 2 | The first half is proven by Task 6. Move `.env` aside, run `make up`, expect the refusal, restore `.env` |
| 3 | After 5 minutes of traffic, count orders by status with `psql`; search the logs of `checkout`, `payments` and `traffic` for `"level": "error"`. Expected: only `paid`, apart from orders in progress, and no errors |
| 4, 5 | `make break-provider`, wait 10 s, check new orders, payments' log and `/status` from inside the network. After one more minute, every container is healthy and about 120 orders arrived in that minute |
| Review Focus 3 | Still in the outage, `time make down`. Expected: under 15 s, and `traffic` did not need to be killed |
| 6 | `make up`, `make break-provider`, `make restore-provider`, wait 10 s: new orders are `paid` and the status page is operational |
| 7 | Note container start times, `make record-deploy SERVICE=payments VERSION=1.4.2`, compare. Also run it without `VERSION`: refused |
| 8 | Compare the counts of orders and deploys from before and after a `make down && make up` |
| 9 | `id -u` in the image prints `10001`; `docker compose ps` shows no `->` |

- [ ] **Step 3: Final check**

Run: `make check && git add -AN && uv run pre-commit run --all-files`
Expected: all pass.

- [ ] **Step 4: Report that the work is ready, with the acceptance results, and wait for the user's approval.** Do not commit before it.

---

### Task 8: Pull request (after approval)

- [ ] **Step 1: Commit**, each with the attribution line the session gives:

1. `docs: simplify the design and add best-practice rules` (parent design, decision record, `CLAUDE.md` rules, task list changes)
2. `docs: add demo payment system spec and plan`
3. `feat: add demo payment system` (code, tests, configuration, README, commands in `CLAUDE.md`, task 2 ticked)

- [ ] **Step 2: Check a fresh clone.** Clone the branch into the scratchpad and run `make install && make check`. Expected: passes. Delete the clone.

- [ ] **Step 3: Rebase on `origin/main`, push, and open the PR** with what was added and each acceptance result.

- [ ] **Step 4: Review.** Run `/clean-code:review <pr> --fix`, rerun `make check` and any affected acceptance item, then commit all fixes as one commit and push. No findings means no commit.

- [ ] **Step 5: Report the PR link and stop.** Do not merge until told to.
