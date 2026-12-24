# Task 2, Demo payment system: design

Approved 2026-12-24. Parent: [incident investigator design](2026-12-23-incident-investigator-design.md).

## Goal

Give the investigator something real to investigate: a small payment system under constant traffic that one command can break. When the provider stops responding, customers' payments fail, the logs show why, and the provider's status page reports the outage.

**Done when** every item under [Acceptance](#acceptance) has been run and passes.

**Not in this task:** metrics endpoints, log collection, dashboards and alerts (3); the tools that read logs, deploys and provider status (4); other ways to break the provider, faults caused by deploys, and a status page that is wrong (12, if the recorded incidents need them).

**It has failed if** an outage has to be faked by writing log lines instead of happening, the symptoms do not point to the provider, or the demo's logs simply state the answer.

## Layout

```
demo/                      a separate uv project with its own lockfile
  pyproject.toml  uv.lock  .python-version
  Dockerfile  .dockerignore
  schema.sql
  src/payment_demo/
  tests/
```

The demo and the investigator share no code. The demo is one package and one image; each service is a different command of that image. Its services may share code with each other, such as the logging setup.

Libraries: FastAPI, uvicorn, Pydantic, httpx2, psycopg, Typer, structlog. There are only a few simple queries, so no SQLAlchemy. Versions are pinned exactly.

## Services

```
traffic -> checkout -> payments -> provider
               |
               +--> demo-postgres
```

| Service | Does |
|---|---|
| `checkout` | `POST /orders` stores the order as `pending`, asks payments to charge it, then marks it `paid` or `failed` |
| `payments` | `POST /payments` charges an order through the provider and answers with the result. Stores nothing |
| `provider` | The fake third party. `POST /charges` accepts a charge; `GET /status` is its status page |
| `traffic` | Sends 2 orders a second to checkout, with random amounts |
| `demo-postgres` | PostgreSQL, separate from the investigator's |

- Amounts are positive whole cents in a single currency. Requests are validated; invalid ones get a 422.
- **No database transaction stays open during an HTTP call.** Otherwise an outage would use up the connections and look like a database problem.
- **Traffic keeps its rate during an outage.** It starts each order on schedule without waiting for earlier ones to finish.
- `checkout`, `payments` and `provider` have `GET /health`. For checkout it also checks the database. None checks the next service, so a provider outage does not make them unhealthy.

### When a payment fails

| Where | Behaviour |
|---|---|
| Payments calls the provider | 2-second timeout, no retry. Any failure is logged with its reason and answered with a 502 |
| Checkout calls payments | 5-second timeout, longer than the provider's, so payments always reports first. On any failure marks the order `failed` and answers 503 |
| Traffic calls checkout | 10-second timeout. Logs the failure and carries on |

A real payment that times out may still have been charged. Here the provider never charges during an outage, so `failed` is correct.

## Breaking the provider

| Command | Does |
|---|---|
| `make break-provider` | Starts the outage |
| `make restore-provider` | Ends it |

During an outage `POST /charges` holds each request for 30 seconds and then answers 503. Payments has given up long before that. About 60 requests are held at once, so the handler must be async; otherwise the held requests would block the status page too. `GET /status` keeps answering at once:

```json
{"status": "major_outage", "message": "Charge requests are not being processed.", "since": "2026-12-24T19:50:00Z"}
```

When healthy, `status` is `operational`, `message` says all systems are operational, and `since` is null.

The commands run inside the provider container and create or delete a marker file, which the provider checks on every request. Its creation time is `since`. There is no HTTP endpoint for breaking the provider, so nothing on the network can do it, the investigator included. Both commands are safe to repeat: breaking twice keeps the original start time. The marker is on a tmpfs mount, so restarting the provider ends the outage.

## Deploy history

A `deploys` table: service, version, time.

`make record-deploy SERVICE=payments VERSION=1.4.2` adds a row with the current time. Nothing restarts and behaviour does not change. The service must be `checkout` or `payments`. Task 4 reads this table through a read-only database user that it adds.

## Database

One database, with tables `orders` and `deploys`. An order interrupted by a crash stays `pending`; nothing cleans it up.

PostgreSQL runs `schema.sql` when the volume is first created. The data is disposable, so there are no migrations: after a schema change, delete the volume.

**Password.** `DEMO_POSTGRES_PASSWORD`, separate from the investigator's, so the investigator never holds a password that can change the demo. When `.env` is missing, `make up` creates it with both passwords, and still refuses if either database volume exists. It never edits an existing `.env`: one from task 1 needs the new line added by hand once, and Compose stops with a message that says so. `.env.example` lists it too.

## Logs

One JSON object per line on standard output, with time, level, service, event, and the order ID where there is one, so one order can be followed across services.

- Checkout and payments each log an order's result once, with its duration. Failures are logged as errors. The provider timeout is logged by payments as `provider did not respond`.
- Request bodies, passwords and connection strings are never logged.
- **The provider is a third party, so its logs are not evidence.** Task 3 must not collect them. The break and restore commands write nothing to any service's log.

## Running it

- `make up` builds the demo image and starts the demo with everything else.
- The image follows the investigator's: multi-stage, pinned by digest, non-root, no uv or source tree in the final stage.
- Services use the existing hardening settings, restart unless stopped and publish no ports. Checkout waits for a healthy database, and traffic for healthy checkout, payments and provider.
- The demo's container logs have a size limit, because Docker's default never rotates them and traffic never stops.
- `make down` is quick even during an outage: HTTP services wait at most 5 seconds for open requests, and Compose's `init` passes the stop signal to traffic.
- Every service has a healthcheck. Traffic has no HTTP server, so it updates a file each time it sends an order, and the check fails when that file is older than 10 seconds.
- `make check` also covers the demo's lockfile, formatting, lint, types and tests. Ruff's rules are inherited from the root `pyproject.toml` with `extend`, not copied. This needs the root's test exemptions widened from `tests/**` to `**/tests/**`.

## Tests

- **HTTP behaviour**, with the next service faked: success, timeout, connection error and unexpected answer, for both checkout and payments, including the answer given and, for checkout, the stored status.
- **Database code**, against a real PostgreSQL started by Testcontainers with `schema.sql`. This means `make check` now needs a running Docker Engine. Testcontainers ignores `DOCKER_CONTEXT`, so the Makefile gives it the address of the native engine.
- **Provider:** healthy, broken, broken twice, restored; the status page answers while a charge is held.
- **Traffic:** keeps its rate when checkout is slow, and survives checkout being down.
- **Deploys:** a valid one is stored, an unknown service is refused.

## Acceptance

1. `make check` passes on a fresh clone.
2. `make up` ends with every service healthy. With an `.env` from task 1 it stops and names the missing password; with no `.env` but a demo volume, it refuses.
3. With no outage, 5 minutes of traffic produces paid orders and no errors.
4. Within 10 seconds of `make break-provider`, new orders fail, payments logs `provider did not respond`, and the status page reports the outage.
5. During the outage every container stays healthy and orders still arrive at about 2 a second.
6. Within 10 seconds of `make restore-provider`, orders are paid again and the status page is operational.
7. `make record-deploy` adds a row and no container restarts.
8. Orders and deploys are still there after `make down` and `make up`.
9. The image runs as a non-root user, and `docker compose ps` shows no published ports.

## Documents to update in the same pull request

- `README.md`: what the demo is and its three commands.
- `CLAUDE.md`: the new commands, and that `make check` needs Docker.
- `docs/PROGRESS.md`: tick task 2.

## Kept simple on purpose

The demo exists to be investigated, so it has only what an investigation needs: no user accounts, web page, refunds, stored payment records, payment retries, message queue or migrations.

## Calls made here

Decided by the project owner: payments fail during an outage, the status page reports it, and deploys are records only. The rest are calls made while writing:

1. No response is the only way to break the provider. It is the outage in the parent design's example, and stage 1 needs no other.
2. An outage affects every charge, so nearly all orders fail. The 12% in the parent design's example report is illustrative.
3. No background error rate when healthy. Task 3 can add one if the alert needs it.
4. One image for all demo services, and a separate PostgreSQL container for the demo.
5. A marker file breaks the provider, not an HTTP endpoint.
6. `schema.sql` instead of Alembic, because the demo's data is disposable.
7. Metrics wait for task 3, which is the first to use them.
8. Payments stores nothing. The order holds the outcome and the logs hold the reason.
9. Orders pile up while the demo runs, about 170,000 a day. Nothing deletes them; deleting the volume does.
10. `psycopg[binary]`, although its documentation prefers a locally built version for production. Building it needs a compiler and more image stages, which a demo does not justify.
