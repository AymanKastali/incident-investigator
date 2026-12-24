# Task 4, Evidence and source tools: design

Approved 2026-12-24, after a check against official guidance. Parent: [incident investigator design](2026-12-23-incident-investigator-design.md).

## Goal

Give the workers of task 5 a safe way to look at the live system, and a place to keep what they saw. Five read-only tools answer questions about logs, metrics, deploys and provider status. What a tool returned can be stored under an ID and read back unchanged, so a citation can be checked against it.

**Done when** every item under [Acceptance](#acceptance) has been run and passes.

**Not in this task:** calling the tools from an agent, turning a failure into a gap, and the citation check (5); storing investigations and reports (6); storing alerts (7); retries (8).

**It has failed if** a tool can change anything, an unreachable source looks like a quiet one, or a known secret pattern reaches storage or a model.

## Parts

```
worker (task 5) --MCP--> source-tools --> loki, prometheus, provider status page, demo-postgres
       |
       +--> evidence table in postgres
```

| Part | Does |
|---|---|
| `source-tools` | New Compose service, running the MCP server from the investigator's image. Holds the access to the sources, but not the investigator's database password |
| Evidence storage | Python functions used by the investigator's own process. They save a tool result and read it back |
| `migrate` | Command that creates or updates the investigator's tables |

The MCP server never writes evidence, so it stays read-only. The process that runs the workers saves each result before a model sees it.

New libraries, checked on 2026-12-24: `mcp` 2.4.1, `httpx2` 2.18.2, `psycopg[binary]` 3.3.11, `SQLAlchemy[asyncio]` 2.1.10, `alembic` 1.20.1, `structlog` 26.1.0, `pydantic` 2.14.4, `uvicorn` 0.58.0, and `testcontainers` 4.16.0 for tests.

## The tools

| Tool | Arguments | Returns |
|---|---|---|
| `count_log_events` | service, period | Each different log event with its level and count, most frequent first, at most 20 |
| `search_logs` | service, period, optional level, optional text | How many lines match, and the 10 oldest |
| `get_request_metrics` | service, period | For up to 10 equal steps: requests per second, percentage failed, average duration by outcome, and whether Prometheus could read the service |
| `list_deploys` | period | Deploys of both services, newest first, at most 20 |
| `get_provider_status` | none | What the status page says now, and when it was read |

**Arguments**

- Service is `checkout` or `payments`. Level is `info`, `warn`, `error`, `critical` or `unknown`, as Loki detects it: it turns `warning` into `warn`. A crash message that is not JSON is usually `unknown`.
- A period is a start and an optional end, both with a time zone. Without an end it runs until now. It is refused if it ends before it starts, ends in the future, is longer than 24 hours or falls outside the years 1 to 9999 in UTC.
- The search text has 1 to 200 characters and no control characters. It is matched exactly and case-sensitively. It is escaped before it goes into the log query, so it cannot change the query.
- A refused argument is a tool error that says what is allowed, so the model can correct itself.
- Every answer also carries a list of the data that is missing behind it, in the MCP result's `_meta` field under `incident-investigator/missing-data`. It is empty when nothing is missing. Added in [task 5](2026-12-24-planner-and-workers-design.md#missing-data-is-a-gap-too), which describes what counts as missing.

**Results** are short plain text, because that is what the model reads and quotes.

- The first line states the service and period covered. If something was left out, the result says how much: "362 lines match; the 10 oldest follow".
- **The search text is never repeated in the result.** Otherwise a model could search for "database down", find nothing, and still quote those words from the evidence.
- Metric steps are at least 30 seconds, so a short period has fewer of them.

### Nothing found is not the same as nothing known

| Situation | Result |
|---|---|
| Lines exist, none match | Says so, with the number of lines the service logged in the period |
| No lines at all from the service | Says that it logged nothing or its logs were not collected |
| Collection stopped partway through the period | Both log tools give the times of the service's first and last collected line in the period, so a missing stretch at either end shows |
| A search by level leaves out lines of level `unknown` | Says how many there are |
| Log lines that are not JSON | Counted as their own entry, never dropped |
| More than 500 different events | `Could not check`, because Loki refuses the query. A shorter period works |
| Prometheus has no measurements for a step | `no data`, never 0 |
| Measured, but no requests in a step | `no requests`, never 0% failed |
| A source times out, refuses, or answers with something unreadable | A tool error that says `Could not check`, then names the source and the reason |

The text does not judge a missing stretch, because a quiet service looks the same. It only makes it visible. The list of missing data names it, with both explanations.

Every failure is an MCP tool error, never an ordinary result, so none can be quoted as evidence. The wording separates a refused argument from a source that could not be checked, and task 5 copies it into the gap.

Each tool call has a 5-second limit and is tried once. The error message contains no address, password or stack trace; the details go to the server's own log.

## Text from outside

Log lines, event names, deploy versions and the status page's text are untrusted. All of it passes through one function before it enters a result:

1. **Remove control and invisible characters.** A log message therefore cannot carry instructions a person cannot see, and PostgreSQL can store it.
2. **Remove secrets.** Each match becomes `[secret removed]`. The patterns: `Authorization` values, bearer tokens, cookie headers, passwords inside URLs, values of fields named like password, passphrase, secret, token or API key (in JSON, including whole objects and lists, and in `key=value` and `key: value` form), JSON web tokens, private key blocks, and the key formats of AWS, GitHub, Slack and Stripe.
3. **Put it on one line**, so that a log message cannot imitate another line of the result.
4. **Shorten it** to 500 characters, keeping the start and the end, because the end of a stack trace names the error. The cut is marked.

Invisible characters go first, because one inside the word `password` would hide a secret from the patterns. Secrets are removed before shortening, because half a secret no longer matches its pattern. This happens in the MCP server, so nothing that calls a tool can receive the original. Evidence storage applies step 2 to the `arguments` as well, because their search text comes from the model.

The provider is a third party, so at most 64 KB of its answer is read and redirects are not followed.

A plain lower-case word after `token:` or `Bearer` is kept, because it usually says what went wrong, as in `invalid token: expired`. This will miss secrets in other formats, and a private key printed over several log lines. The README says so. Telling the model to treat this text as data is part of task 5.

## Evidence

One table, `evidence`:

| Column | Content |
|---|---|
| `id` | A number the database assigns. Shown and cited as `E12` |
| `investigation_id` | UUID of the investigation it belongs to |
| `tool`, `arguments` | What was asked, with secrets removed |
| `content` | The exact text the tool returned |
| `collected_at` | When it was saved |

- **Evidence is only ever added.** There is no function to change or delete it, so an old citation always points at the same text.
- Reading needs both the investigation and the ID, so a report cannot cite another investigation's evidence.
- Repeating a step after a crash adds a second copy under a new ID, which does no harm.
- Numbers are unique across investigations. That avoids two parallel workers taking the same one, but a report may start at `E57`.
- Tool errors are not evidence. Task 5 records them as gaps.

**Migrations.** Alembic, with the migration files inside the package so the image contains them. `incident-investigator migrate` applies what is missing and is safe to repeat. `make up` runs it once PostgreSQL is healthy, as its own step like `model-setup`. Migrations only go forward.

## Access

- **Token:** every request must carry `SOURCE_TOOLS_TOKEN`, or it gets a 401. Only the healthcheck is open. Without this, the demo's containers, the provider included, could read the logs through the tools.
- **Load:** at most 8 tool calls run at once. Another one is refused with a tool error that says to try again.
- **Deploys:** a new database user, `investigator_reader`, may read the `deploys` table and nothing else, and its queries stop after 5 seconds. Every user could create temporary tables by default, so that right is taken from everyone but the owner of the demo database. A new file, `demo/reader.sql`, creates it with `DEMO_READER_PASSWORD`. The file runs after `schema.sql` when the volume is first created.
- **An existing demo database keeps its data.** PostgreSQL does not run the new file there, so the README gives one command that does. Until then `list_deploys` returns an error and the other tools work.
- **`.env`:** `make up` generates both new values with the others when `.env` is missing. An existing `.env` needs the lines added; Compose stops and names what is missing.
- **Networks:** `source-tools` joins `default`, for the provider, the demo database and future workers, and `monitoring`, for Loki and Prometheus. It publishes no port, and refuses requests with an unexpected `Host` or `Origin`.
- **Container:** the existing hardening, a non-root user and a read-only filesystem.
- Its healthcheck covers only itself. A source that is down must not make it unhealthy, and it does not wait for the sources to start.
- Every tool call is logged as JSON with the tool, outcome and duration, but not the token, the search text or the result.

## Tests

In `make check`, which now needs Docker for the investigator's tests too:

- **Outside text:** every secret pattern, alone and inside JSON; ordinary text left alone; line breaks and invisible characters; shortening, with a secret across the cut. One test per tool that returns outside text proves it goes through the function.
- **Log tools**, against a real Loki started by Testcontainers: counts, the oldest lines, lines that are not JSON, search text full of query syntax, both kinds of "nothing found", collection that stops partway, and lines of unknown level.
- **Metrics and status page**, with faked answers: normal, no data, no requests, timeout, refused connection, error status, redirect, and an unreadable or oversized answer.
- **Deploys**, against a real PostgreSQL with the demo's two SQL files: reading works; writing, and reading `orders`, are refused.
- **Evidence**, against a real PostgreSQL: saved text comes back unchanged, another investigation cannot read it, saving twice gives two IDs, and a secret in the arguments is removed.
- **Migrations:** an empty database reaches the latest version, a second run changes nothing, and the tables match the Python definitions.
- **Server**, through a real MCP client: exactly these five tools, all marked read-only; a missing or wrong token, host or origin is refused; a call above the limit is refused; an unexpected error reveals nothing.

## Acceptance

Tool calls are made with an MCP client in a throwaway container on the Compose network.

1. `make check` passes on a fresh clone.
2. `make up` ends with every service healthy and the `evidence` table present, and a second run changes nothing. With an `.env` from task 3 it stops and names what is missing.
3. With no outage, every tool answers, `count_log_events` shows no errors and the provider is operational.
4. During `make break-provider`, `count_log_events` and `search_logs` show `provider did not respond`, `get_request_metrics` shows checkout failing after about 2 seconds, and the status page reports the outage.
5. On a demo database from task 2, the README's command adds the reader without losing orders or deploys. After `make record-deploy`, `list_deploys` shows the deploy.
6. The metric figures match the same period in Grafana.
7. With Loki, Prometheus, the provider and the demo database stopped one at a time, the matching tools return an error within 6 seconds, the others still work, and `source-tools` stays healthy.
8. With Alloy stopped, a period after the stop reports that no logs were collected, not that there were no errors. A period that includes the stop shows the last collected line at about that time.
9. `investigator_reader` cannot write to `deploys` or read `orders`.
10. `source-tools` runs as a non-root user on a read-only filesystem, publishes no port and does not have the investigator's database password. From the provider's container, a tool call without the token is refused.
11. Evidence is still there after `make down` and `make up`.

## Documents to update in the same pull request

- `README.md`: the tools, the two new `.env` lines, the command that adds the reader to an existing demo database, and what secret removal misses.
- `CLAUDE.md`: what `make up` and `make check` now do.
- Parent design: evidence is the text a tool returned, after secrets are removed, not the raw source.
- `docs/decisions/0003-tools.md`: the MCP server as its own service, no LangChain adapter, and that the server has now been run.
- `.env.example` and the Makefile's password list: `DEMO_READER_PASSWORD` and `SOURCE_TOOLS_TOKEN`.
- `docs/PROGRESS.md`: tick task 4.

## Departures from best practice

| Departure | Best practice | Why it is accepted |
|---|---|---|
| One shared token over plain HTTP | OAuth, as the MCP specification describes for HTTP, and TLS | One client and one server on one machine. OAuth needs an authorization server |
| A limit on calls at once, not on calls per minute | The MCP specification requires a rate limit | It protects the sources from overload, and there is one trusted client. Task 10 limits each investigation |
| The investigator uses PostgreSQL's administrator account, so "only ever added" is enforced by code alone | A restricted account for the running program, another for migrations | The account dates from task 1. Splitting it belongs with task 16, which reworks every password |
| Loki accepts writes from `source-tools` | Read-only access enforced by the source | Loki has no users of its own. No tool sends anything, and a login needs another proxy |
| `psycopg[binary]` | A locally built version | Same reason as in task 2: building it needs a compiler and more image stages |

## Kept simple on purpose

No resources or prompts in the MCP server, response caching, paging, raw query tool, evidence expiry, or removal of personal data such as card numbers (the demo logs none).

## Calls made here

All made while writing, for the project owner to check:

1. **The MCP server is a separate service over HTTP**, not a child process of the investigator. The process that talks to the model then holds no access to the sources. The cost is one more container.
2. **`langchain-mcp-adapters` cannot be used in task 5.** Its latest version, 0.3.2, requires `mcp` below 2. Task 5 needs its own step around each call anyway, to save the evidence.
3. **Two log tools.** Counting shows what is unusual without the model knowing what to search for; searching gives exact lines to quote.
4. **No `investigations` table yet.** Task 6 or 7 adds it with the first data that needs it.
5. **Tools cover checkout and payments only.** Investigating a stopped monitoring service waits for task 7's decision on `ServiceDown`.
6. **The limits** (24 hours, 10 lines, 20 events, 500 characters, 5 seconds, 64 KB, 8 calls) are starting values, chosen to fit an 8,192-token context.
7. **The newest few seconds of logs can be missing**, because Alloy delivers them with a delay.

## Checked against official guidance

| Source | Result |
|---|---|
| [MCP tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools), security section | Inputs are validated and outputs cleaned. The first draft had no access control or load limit; both were added |
| [MCP over HTTP](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http) | `Origin` is checked. Authentication was missing and was added, more simply than the specification's OAuth |
| [Loki pipeline errors](https://grafana.com/docs/loki/latest/query/query_reference/) | A count fails if any line is not JSON, so the query drops the error label to keep such lines |
| [OWASP: prompt injection](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html) | Least privilege and typed arguments were there. Removing invisible characters was added |
| [OWASP: logging](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html) | Line breaks, tokens and passwords are kept out of the logs |
| [OWASP: Docker](https://cheatsheetseries.owasp.org/cheatsheets/Docker_Security_Cheat_Sheet.html) | The read-only filesystem was added. Memory and CPU limits are missing for every service in the project, and this task does not add them |

**Tried while writing.** Against the running stack, reading only: the event counts, the line search, and the metric queries over 15 minutes without an outage. In throwaway copies: the reader on a new and an existing database; migrations from an installed package, twice, matching the Python definitions; Loki under Testcontainers, ready in 17 seconds; and an MCP 2.4.1 server that refused a missing token and a wrong host or origin, and hid the text of an unexpected error. The first run of the full server in its container, on the same day, confirmed the metric queries during an outage against Grafana, and a test confirmed the limit on calls at once.

## Changed while planning and building

| First draft | Now | Why |
|---|---|---|
| Remove secrets, then invisible characters | Invisible characters first, then secrets, then line breaks | A hidden character inside `password` would get the secret past the patterns, and removing it later would restore it |
| `SQLAlchemy` | `SQLAlchemy[asyncio]` | Async workers need it |
| The reader may read `deploys` and nothing else | Temporary tables are also revoked in the demo database from everyone but its owner | Otherwise it could create them |
| Nothing about the search text's form | 1 to 200 characters, no control characters | PostgreSQL cannot store a NUL in the arguments, and a log line has no line break to find |
| Nothing about very many different events | More than 500 is a `Could not check` error | Loki refuses the query |
| Level `warning` | Level `warn` | Loki stores `warning` as `warn`. A search for `warning` would find nothing and look like a quiet service |
| Nothing about a very low request rate | Below 0.1 per second reads `less than 0.1 requests/s` | `0.0` would look like no requests |
| Secrets in JSON and `key=value` form only | Also `key: value`, whole JSON objects and lists, passphrases, bare bearer tokens, cookies, and URL passwords with a slash | A check of the finished task found that they got through |
