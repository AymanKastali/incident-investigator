# Evidence and Source Tools Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or superpowers:subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. **This repo overrides both skills: no commits before Task 10, and no review before the PR is open.** Load the `clean-code` skill before writing production code.

**Goal:** Five read-only tools answer questions about the live system, and what they returned can be stored under an ID and read back unchanged.

**Architecture:** One new long-running service, `source-tools`, serves the tools over MCP and holds the access to Loki, Prometheus, the provider's status page and the demo database. Evidence storage is a pair of async functions for the investigator's own process. A one-shot `migrate` service creates the table.

**Tech Stack:** MCP Python SDK, httpx2, psycopg 3, SQLAlchemy, Alembic, Pydantic, structlog, uvicorn, Typer, Testcontainers.

**Spec:** `docs/superpowers/specs/2026-12-24-evidence-and-source-tools-design.md`

## Global Constraints

- The investigator and the demo share no code. Metric names and service names are written again here.
- The tools cannot change anything. All five are marked read-only. No raw query is ever an argument.
- Every failure is an MCP tool error, never an ordinary result. A source failure starts with `Could not check`.
- Limits: 24 hours per period, 10 lines, 20 events, 20 deploys, 10 metric steps of at least 30 seconds, 500 characters per outside text, 5 seconds per call, 64 KB of the status page, 8 calls at once. One try, no retries.
- Everything that comes from a source as text goes through `clean_outside_text`. The search text never appears in a result.
- Never log the token, the search text, a result, or an httpx2 error's own message: it contains the query.
- `source-tools` publishes no port, runs as non-root on a read-only filesystem, and never receives `POSTGRES_PASSWORD`.
- No code for later tasks: no agent, gap, citation check, `E12` formatting, retry, `investigations` table or resource in the MCP server.
- Never delete a data volume. Never print `.env`.

**Pins:** runtime `mcp==2.4.1`, `httpx2==2.18.2`, `psycopg[binary]==3.3.11`, `sqlalchemy[asyncio]==2.1.10`, `alembic==1.20.1`, `structlog==26.1.0`, `pydantic==2.14.4`, `uvicorn==0.58.0`; development `testcontainers==4.16.0`. Test images use the digests in `compose.yaml`.

**Learned from a trial of these versions:**

- SQLAlchemy's async engine needs the `asyncio` extra. Without it the import fails.
- The SDK puts `Error executing tool <name>: ` before each tool error. `ToolError.__cause__` is the original: a Pydantic `ValidationError` for a refused argument, or the tool's own `ToolError`. Overriding `MCPServer.call_tool` sees every call, refused ones included.
- `MCPServer(log_level=None)` leaves logging alone. `structured_output=False` keeps results plain text.
- MCP over HTTP can be tested in one process: `Client(streamable_http_client(url, http_client=AsyncClient(transport=ASGITransport(app))))`, inside `app.router.lifespan_context(app)`.
- Loki needs about 17 seconds to start. It refuses lines more than an hour older than the newest of the same stream, and does not find unflushed lines older than 3 hours.
- Loki refuses a query with more than 500 different events, even inside `topk`.
- Loki string literals are Go's: write them with `json.dumps(text, ensure_ascii=False)`. With escaped surrogate pairs an emoji breaks the query.
- Files in `/docker-entrypoint-initdb.d` run in alphabetical order, so `reader.sql` would run before `schema.sql`.
- Every PostgreSQL user may create temporary tables unless that is revoked.
- `aiter_raw` fails on an httpx2 mock response built from bytes. Build it from an async generator.

## Changes to the spec

Found while planning. Task 9 writes them into the spec.

| Spec says | Plan does | Why |
|---|---|---|
| Remove secrets, then invisible characters | Invisible characters first, then secrets, then line breaks | A hidden character inside `password` would get the secret past the patterns, and removing it later would restore it |
| `SQLAlchemy` | `sqlalchemy[asyncio]` | Needed by async workers |
| The reader may read `deploys` and nothing else | Also revokes temporary tables in the demo database from everyone but its owner | Otherwise it can create them |
| Nothing about the search text's form | 1 to 200 characters, no control characters | PostgreSQL cannot store a NUL in the arguments, and a log line has no line break to find |
| Nothing about very many different events | More than 500 is a `Could not check` error | Loki refuses the query. A shorter period works |

## Review Focus

1. A model cites an invented ID too large for the database: `find_evidence` returns `None` instead of failing. (Task 3)
2. A log line hides a zero-width character inside `password=...`: the value is still removed. (Task 1)
3. A service logs more than 500 different events: a tool error, never a partial count. (Task 5)
4. One order in 5,000 fails: the result says `less than 0.1% failed`, never `0% failed`. (Task 6)
5. A search text contains a NUL or a line break: refused with the reason, so it never reaches Loki or the evidence table. (Task 8)

## Files

Under `src/incident_investigator/`:

| File | Responsibility |
|---|---|
| `secret_removal.py` | The secret patterns |
| `json_logging.py` | JSON logs on standard output |
| `database.py` | Address of the investigator's database, and running the migrations |
| `evidence.py` | The `evidence` table, saving and reading |
| `migrations/env.py`, `migrations/versions/0001_create_evidence.py` | Alembic |
| `source_tools/outside_text.py` | Cleaning untrusted text |
| `source_tools/period.py` | The period argument, its rules and its wording |
| `source_tools/failures.py` | Turning a source's failure into a tool error, and the 5-second limit |
| `source_tools/logs.py`, `metrics.py`, `deploys.py`, `provider_status.py` | One source each: query it and write the result text |
| `source_tools/tool_server.py` | The MCP server class: calls at once, error wording, one log entry per call |
| `source_tools/app.py` | The five tools' signatures, the token check, the health route |
| `cli.py` | Modified: commands `migrate` and `source-tools` |

Elsewhere: `demo/reader.sql` (new); `compose.yaml`, `Makefile`, `.env.example`, `pyproject.toml`, `uv.lock` and the documents (modified). Each module gets `tests/test_<module>.py`.

---

### Task 1: Cleaning outside text

**Files:** Create `secret_removal.py`, `source_tools/__init__.py`, `source_tools/outside_text.py` and their tests. Modify `pyproject.toml`, `uv.lock`.

**Produces:** `remove_secrets(text: str) -> str` and `clean_outside_text(text: str) -> str`.

- [ ] **Step 1: Add the dependencies.** Run `uv add` with the runtime pins and `uv add --dev testcontainers==4.16.0`. In `pyproject.toml`, ignore `S105` and `S106` for tests and `N999` for `**/migrations/versions/*`, and add the demo's `runtime-evaluated-base-classes` setting.

- [ ] **Step 2: Write the failing tests.** Build each fake secret from parts, such as `"AKIA" + "A" * 16`, or the gitleaks hook refuses the commit.

`test_secret_removal.py`, where `X` stands for `[secret removed]`:

| Input | Output |
|---|---|
| `{"password": "hunter2", "level": "error"}` | `{"password": X, "level": "error"}` |
| `{"db_password":"a\"b","x":1}` | `{"db_password":X,"x":1}` |
| `{"msg": "{\"api_key\": \"abc\", \"n\": 1}"}` | `{"msg": "{\"api_key\": X, \"n\": 1}"}` |
| `{"token": 123, "a": 2}` and `{"tokens": ["a","b"], "a": 2}` | Only the value is replaced |
| `login password=abc user=bob` | `login password=X user=bob` |
| `https://u:p@ss@host/x?token=abc&y=1` | `https://u:X@host/x?token=X&y=1` |
| `Authorization: Bearer abc.def failed for bob` | `Authorization: X failed for bob` |
| `{"m":"Authorization: Basic Zm9v","level":"error"}` | `{"m":"Authorization: X","level":"error"}` |
| A private key block over several lines, with text after it, and one with no end | Block replaced, following text kept; without an end, everything after the start is removed |
| A JSON web token, and one key each of AWS, GitHub (`ghp_`, `github_pat_`), Slack and Stripe, alone and inside JSON | Replaced |
| `provider did not respond`, `invalid token: expired`, a normal payments line, `user@host` | Unchanged |

Also `test_long_hostile_text_is_handled_quickly`: 256 KB made of each of `password`, `\`, `eyJ-`, `://a:`, `"`, `authorization ` finishes within 2 seconds each. The trial took under 0.1.

`test_outside_text.py`:

| Test | Assertions |
|---|---|
| `test_puts_text_on_one_line` | `"a\r\nb\tc\u2028d"` becomes `"a b c d"` |
| `test_removes_invisible_characters` | Zero-width space, right-to-left override, a Unicode tag character, a variation selector, U+3164, NUL and ESC are gone |
| `test_finds_a_secret_split_by_an_invisible_character` | `"pass\u200bword=abc"` becomes `"password=[secret removed]"` |
| `test_shortens_long_text` | 2,000 characters become exactly 500, keeping the start and the end, with ` [cut] ` between them |
| `test_keeps_text_of_500_characters` | Unchanged |
| `test_removes_a_secret_across_the_cut` | No part of the secret remains |

Run: `uv run pytest tests/test_secret_removal.py tests/test_outside_text.py`. Expected: FAIL, modules not found.

- [ ] **Step 3: Implement `secret_removal.py`** with these tried patterns. Each keeps its group 1 and replaces the rest: `pattern.sub(rf"\g<1>{MARKER}", text)`, in this order. Every repetition is bounded or starts only once per run, so hostile text cannot make them slow. Give each pattern a name in the code.

```python
_SECRET_NAME = r"(?:password|passwd|pwd|secret|token|api[_-]?key)[\w.-]{0,40}"

# Private key block
re.compile(
    r"()-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)
# Authorization value
re.compile(
    r"""(authorization\\{0,8}["']?\s{0,5}[:=]\s{0,5}\\{0,8}["']?)(?:digest [^\r\n]*|(?:[\w-]{1,40}\s{1,5})?[^\s"'\\,]+)""",
    re.IGNORECASE,
)
# Password in a URL
re.compile(r"""(://[^\s/:@"']{0,200}:)[^\s/"']+(?=@)""")
# JSON field, also inside an escaped JSON string
re.compile(
    rf"""({_SECRET_NAME}\\{{0,8}}["']\s{{0,5}}:\s{{0,5}})(?:(?P<quote>\\{{0,8}}["']).*?(?:(?<!\\)(?P=quote)|\Z)|\[.*?(?:\]|\Z)|[^\s,}}\]]+)""",
    re.IGNORECASE | re.DOTALL,
)
# key=value
re.compile(
    rf"""({_SECRET_NAME}\s{{0,5}}=\s{{0,5}})(?:(?P<quote>\\{{0,8}}["']).*?(?:(?<!\\)(?P=quote)|\Z)|[^\s&"'\\]+)""",
    re.IGNORECASE | re.DOTALL,
)
# JSON web token
re.compile(r"()(?<![\w-])eyJ[\w-]+\.[\w-]+\.[\w-]*")
# Keys of AWS, GitHub, Slack and Stripe
re.compile(
    r"()(?:(?:AKIA|ASIA)[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_\w{22,255}|xox[a-z]-[A-Za-z0-9-]{10,255}|xapp-[A-Za-z0-9-]{10,255}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,255}|whsec_[A-Za-z0-9+/=]{10,255})"
)
```

- [ ] **Step 4: Implement `outside_text.py`.** Order: remove invisible characters, remove secrets, turn each run of whitespace into one space, shorten. Invisible means Unicode categories `Cc` (except whitespace), `Cf`, `Co`, `Cs`, `Cn`, plus the characters that render as nothing: U+034F, U+115F, U+1160, U+17B4, U+17B5, U+180B to U+180F, U+2800, U+3164, U+FE00 to U+FE0F, U+FFA0, U+E0100 to U+E01EF.

- [ ] **Step 5: Verify.** Run the command of step 2, then `make lint typecheck`. Expected: all pass.

---

### Task 2: Migrations and the evidence table

**Files:** Create `evidence.py` (table only), `database.py`, `migrations/`, `tests/conftest.py`, `tests/test_database.py`. Modify `cli.py`, `Makefile`.

**Produces:**
- `evidence.Base`, `evidence.Evidence`, with the columns `id`, `investigation_id: UUID`, `tool: str`, `arguments: dict[str, str | None]`, `content: str`, `collected_at: datetime`.
- `database.DATABASE_FROM_ENVIRONMENT = "postgresql+psycopg://"`, which reads the standard `PG*` variables, and `database.migrate(database_url: str) -> None`.
- Command `incident-investigator migrate`.
- Fixtures: `anyio_backend` returning `"asyncio"`; `empty_database_url`, a new database in one PostgreSQL container for the whole run; `migrated_database_url`.

- [ ] **Step 1: Give the investigator's tests the Docker address.** In the `Makefile`, `test` sets `DOCKER_HOST` for both `pytest` commands.

- [ ] **Step 2: Write the failing tests**

| Test | Assertions |
|---|---|
| `test_an_empty_database_reaches_the_latest_version` | `evidence` exists and `alembic_version` holds `0001` |
| `test_a_second_run_changes_nothing` | A stored row is still there, and the version is the same |
| `test_the_tables_match_the_python_definitions` | `alembic.command.check` raises nothing |

Run: `DOCKER_HOST=$(docker context inspect default --format '{{.Endpoints.docker.Host}}') uv run pytest tests/test_database.py`. Expected: FAIL, module not found.

- [ ] **Step 3: Implement.** `id` is `BigInteger, Identity(always=True)`; `arguments` is `JSONB`; `collected_at` is `DateTime(timezone=True)` with `server_default=func.now()`; `investigation_id` is indexed; nothing is nullable. `migrate` builds an Alembic `Config` with `script_location` set to `incident_investigator:migrations` and passes an open connection in `config.attributes["connection"]`, which `env.py` uses. `env.py` has no offline mode, and the migration has no `downgrade`: migrations only go forward. Both migration folders get an `__init__.py`.

- [ ] **Step 4: Add the `migrate` command**, which calls `database.migrate(DATABASE_FROM_ENVIRONMENT)`.

- [ ] **Step 5: Verify.** Run the command of step 2. Expected: PASS.

---

### Task 3: Saving and reading evidence

**Files:** Modify `evidence.py`. Create `tests/test_evidence.py`.

**Consumes:** `remove_secrets` (Task 1), `Evidence` and `migrated_database_url` (Task 2).

**Produces:**

```python
type Sessions = async_sessionmaker[AsyncSession]

async def save_evidence(sessions: Sessions, investigation_id: UUID, tool: str, arguments: Mapping[str, str | None], content: str) -> Evidence
async def find_evidence(sessions: Sessions, investigation_id: UUID, evidence_id: int) -> Evidence | None
```

The caller creates `sessions` with `expire_on_commit=False`.

- [ ] **Step 1: Write the failing tests**

| Test | Assertions |
|---|---|
| `test_saved_text_comes_back_unchanged` | Content with several lines, quotes, `é` and an emoji is equal; `tool`, `arguments` and a `collected_at` with a time zone are there |
| `test_another_investigation_cannot_read_it` | `None` |
| `test_saving_twice_gives_two_ids` | Two IDs, both readable |
| `test_removes_secrets_from_the_arguments` | `{"text": "password=abc", "level": None}` is stored as `{"text": "password=[secret removed]", "level": None}` |
| `test_an_id_that_does_not_exist_finds_nothing` | `None` for `999`, `0`, `-1` and `10**30` |

Run: `DOCKER_HOST=... uv run pytest tests/test_evidence.py`. Expected: FAIL, functions not found.

- [ ] **Step 2: Implement.** PostgreSQL raises `bigint out of range` for `10**30`, so `find_evidence` returns `None` for an ID above `2**63 - 1` without asking.

- [ ] **Step 3: Verify.** Same command. Expected: PASS.

---

### Task 4: Periods, source failures, deploys and the reader

**Files:** Create `source_tools/period.py`, `source_tools/failures.py`, `source_tools/deploys.py`, `demo/reader.sql` and tests for the three modules.

**Consumes:** `clean_outside_text` (Task 1).

**Produces:**

```python
# period.py
class RefusedArgumentError(ToolError)
def format_time(moment: datetime) -> str                       # 2026-12-24T06:15:21.099Z
@dataclass(frozen=True)
class Period:
    start: datetime                                            # both in UTC
    end: datetime
    @classmethod
    def from_arguments(cls, start: datetime, end: datetime | None, now: datetime) -> Period
    def __str__(self) -> str                                   # "<start> to <end>"

# failures.py
class CouldNotCheckError(ToolError)
class UnreadableAnswerError(Exception)
def checking(source: str) -> AbstractAsyncContextManager[None]  # wraps one whole tool call

# deploys.py
async def list_deploys(connection_string: str, period: Period) -> str
```

- [ ] **Step 1: Write the failing tests**

`test_period.py`: without an end it runs until `now`; another time zone becomes UTC. Refused, each naming what is allowed: an end equal to or before the start, an end after `now`, a start after `now` without an end, 24 hours and 1 second, and year 1 with the offset `+14:00`. Exactly 24 hours is accepted.

`test_failures.py`: each case raised inside `checking("the logs")` gives a `CouldNotCheckError` with this text, and the text contains no address:

| Raised | Text after `Could not check the logs: ` |
|---|---|
| `TimeoutError`, `httpx2.TimeoutException`, `psycopg.errors.QueryCanceled` | `no answer within 5 seconds` |
| `httpx2.HTTPStatusError` with 503 | `it answered with status 503` |
| Any other `httpx2.RequestError` | `it could not be reached` |
| Any other `psycopg.OperationalError` | `it could not be reached or refused the login` |
| Any other `psycopg.Error` | `it refused the query` |
| `pydantic.ValidationError`, `UnreadableAnswerError` | `its answer could not be read` |

A block that sleeps longer than the limit (shortened with `monkeypatch`) gives the first text. A `RuntimeError` passes through unchanged. The log entry has the source, the reason and the error's type, not its message.

`test_deploys.py`, on a PostgreSQL started with both SQL files, connected as `investigator_reader`:

| Test | Assertions |
|---|---|
| `test_lists_deploys_newest_first` | Both services, versions and UTC times, only from the period |
| `test_says_when_there_were_none` | `No deploys were recorded in this period.` |
| `test_shows_20_and_says_how_many_there_are` | 23 deploys: 20 lines and `23 deploys; the 20 newest follow` |
| `test_cleans_the_version` | A version with a line break and `password=abc` comes back on one line without `abc` |
| `test_the_reader_can_do_nothing_else` | `INSERT`, `UPDATE` and `DELETE` on `deploys`, `SELECT` on `orders`, `CREATE TABLE` and `CREATE TEMP TABLE` each raise `InsufficientPrivilege` |
| `test_a_slow_query_is_stopped` | `SHOW statement_timeout` is `5s` |
| `test_a_wrong_password_is_a_failed_check` | `CouldNotCheckError` without the user name or host |

Run: `DOCKER_HOST=... uv run pytest tests/test_period.py tests/test_failures.py tests/test_deploys.py`. Expected: FAIL.

- [ ] **Step 2: Write `demo/reader.sql`**

```sql
-- Read-only access to the deploy history, for the investigator.
\getenv reader_password DEMO_READER_PASSWORD
CREATE ROLE investigator_reader LOGIN PASSWORD :'reader_password';
ALTER ROLE investigator_reader SET statement_timeout = '5s';
GRANT SELECT ON deploys TO investigator_reader;
-- Every user has this right by default.
REVOKE TEMPORARY ON DATABASE demo FROM PUBLIC;
```

The test container mounts the files as `1-schema.sql` and `2-reader.sql`, and names its database `demo`.

- [ ] **Step 3: Implement the three modules.** In `Period.from_arguments`, compare and subtract before converting to UTC: converting year 1 overflows. In `checking`, use `asyncio.timeout(5)`, and test `QueryCanceled` before `OperationalError`, its parent. `list_deploys` runs one query, with `count(*) OVER ()` for the total.

The first line is `Deploys of checkout and payments from <period>`, then for example `2026-12-24T06:15:21.000Z payments 1.4.2`.

- [ ] **Step 4: Verify.** Same command. Expected: PASS.

---

### Task 5: The log tools

**Files:** Create `source_tools/logs.py`, `tests/test_logs.py`. Modify `tests/conftest.py`.

**Consumes:** `clean_outside_text`, `Period`, `format_time`, `checking`.

**Produces:**

```python
class LogLevel(StrEnum)          # info, warning, error, critical, unknown
class Service(StrEnum)           # checkout, payments; in source_tools/__init__.py, used by Task 6 too
async def count_log_events(loki: httpx2.AsyncClient, service: Service, period: Period) -> str
async def search_logs(loki: httpx2.AsyncClient, service: Service, period: Period, level: LogLevel | None, text: str | None) -> str
```

- [ ] **Step 1: Add the Loki fixtures.** One container for the whole run, with the image from `compose.yaml` and the real `monitoring/loki.yml`, waiting for `/ready` to answer 200. `log_minutes` gives each test its own 2-minute period from the last 2 hours, and a function that sends lines to it. Each test adds a stream label `test=<its name>`, because Loki refuses lines much older than others of the same stream.

- [ ] **Step 2: Write the failing tests**

| Test | Assertions |
|---|---|
| `test_counts_events_by_level_most_frequent_first` | 3 `payment succeeded` and 1 `provider did not respond` give `3 x info: payment succeeded` above `1 x error: provider did not respond` |
| `test_counts_lines_without_an_event_name_as_their_own_entry` | A traceback line, `{"noevent":1}`, `{"event": ""}` and an empty line give `4 x unknown: (no event name, for example a line that is not JSON)` |
| `test_shows_20_events_and_says_what_is_left_out` | 25 different events: 20 entries and `5 more events with 5 lines are not shown` |
| `test_too_many_different_events_is_a_failed_check` | 501 different events: `CouldNotCheckError` |
| `test_finds_the_oldest_lines` | 12 matching lines across two levels: `12 lines match; the 10 oldest follow`, in time order |
| `test_search_text_cannot_change_the_query` | `x "q" 😀 } \| drop` finds only the line that contains it; `.*` finds nothing; a different case finds nothing |
| `test_never_repeats_the_search_text` | A search for `database down` without a match: the words are not in the result |
| `test_no_match_says_how_much_was_logged` | `No line matches.` and the service's number of lines |
| `test_nothing_collected_is_not_the_same_as_no_errors` | Both tools: `payments logged nothing in this period, or its logs were not collected.` |
| `test_shows_when_collection_stopped` | Lines only in the first half: both tools give the first and last line's times |
| `test_a_search_by_level_counts_lines_of_unknown_level` | Level `error` with a traceback present: `1 line of level unknown was left out`. Not said without a level, or for level `unknown` |
| `test_cleans_lines_and_event_names` | Both tools: a line and an event name with `password=abc` come back without `abc` |
| `test_an_unreadable_answer_is_a_failed_check` | A mock Loki answering `{}`, and one answering HTML |

Run: `DOCKER_HOST=... uv run pytest tests/test_logs.py`. Expected: FAIL.

- [ ] **Step 3: Implement.** Loki's answers are read with small Pydantic models. The queries, all tried, where `<range>` is the period in whole milliseconds, rounded up, such as `[600000ms]`:

| For | Endpoint | Query |
|---|---|---|
| Events | `query` at the end | `sum by (event, detected_level) (count_over_time({service="payments"} \| json event="event" \| drop __error__, __error_details__ <range>))` |
| Count of lines | `query` at the end | `sum(count_over_time({service="payments"} <filters> <range>))`; an empty result means 0 |
| Lines | `query_range`, `direction=forward`, `limit=10` | `{service="payments"} <filters>` |
| First and last line | `query_range`, `limit=1`, `forward` and `backward` | `{service="payments"}` |

- `<filters>` is `| detected_level="error"` and `|= <text>`, each when given. Write the text with `json.dumps(text, ensure_ascii=False)`.
- `query_range` groups lines by stream and level: merge the groups and sort by time.
- A missing `event` label and an empty one are the same entry.
- The unknown-level count uses the same search text.
- Times go to Loki as whole nanoseconds. Never compute them through a float.

The result:

```
Log lines of payments, level error, from <period>
1200 lines collected from the service, the first at <time>, the last at <time>
362 lines match; the 10 oldest follow
3 lines of level unknown were left out
2026-12-24T06:15:21.099Z error: {"event": "provider did not respond", ...}
```

`count_log_events` starts with `Log events of payments from <period>` and the same second line, then the entries.

- [ ] **Step 4: Verify.** Same command. Expected: PASS.

---

### Task 6: Request metrics

**Files:** Create `source_tools/metrics.py`, `tests/test_metrics.py`.

**Consumes:** `Service`, `Period`, `format_time`, `checking`.

**Produces:** `async def get_request_metrics(prometheus: httpx2.AsyncClient, service: Service, period: Period) -> str`

- [ ] **Step 1: Write the failing tests**, with `httpx2.MockTransport` returning Prometheus's JSON:

| Test | Assertions |
|---|---|
| `test_reports_each_step` | 10 minutes: 10 steps of 60 seconds. With 1.9 paid and 0.1 failed per second: `2.0 requests/s, 5.0% failed, average 21 ms when paid, 2003 ms when failed` |
| `test_payments_uses_its_own_metric_and_outcome` | The query names `payments_charge_duration_seconds`, and the text says `when succeeded` |
| `test_a_short_period_has_fewer_steps` | 100 seconds: 3 steps. 10 seconds: one step of 30, and the first line states those 30 seconds |
| `test_missing_measurements_are_no_data` | `no data`, and no `0` in that step |
| `test_no_requests_is_not_zero_percent_failed` | Rates of 0: `no requests`, without `failed` |
| `test_a_small_share_is_not_rounded_to_none_or_all` | 1 in 5,000 failed: `less than 0.1% failed`. 4,999 in 5,000: `more than 99.9% failed`. None: `0% failed`. All: `100% failed` |
| `test_says_whether_prometheus_could_read_the_service` | `up` of 1, 0, 0.5 and missing: `service readable`, `service not readable`, `service readable 50% of the time`, `no data on whether the service was readable` |
| `test_a_failing_prometheus_is_a_failed_check` | Timeout, refused connection, 503, and an unreadable answer |

Run: `uv run pytest tests/test_metrics.py`. Expected: FAIL.

- [ ] **Step 2: Implement.** The number of steps is `min(10, period // 30 s)`, at least 1. A step is the period divided by that number, at least 30 seconds, in whole milliseconds. Three calls to `query_range`, with `start` at the end of the first step, `end` at the period's end and `step=<step>ms`:

```
sum by (outcome) (rate(<metric>_count[<step>ms]))
sum by (outcome) (rate(<metric>_sum[<step>ms]))
avg_over_time(up{job="<service>"}[<step>ms])
```

The metrics are `checkout_order_duration_seconds` (`paid`, `failed`) and `payments_charge_duration_seconds` (`succeeded`, `failed`). Match values to steps by the timestamp rounded to milliseconds. An average is the sum's rate divided by the count's; leave it out for an outcome with no requests.

The first line is `Requests of checkout from <period>, in 10 steps of 60 seconds`. Each step is one line: `<period>: <figures>; <readable>`.

- [ ] **Step 3: Verify.** Same command. Expected: PASS.

---

### Task 7: The provider's status page

**Files:** Create `source_tools/provider_status.py`, `tests/test_provider_status.py`.

**Consumes:** `clean_outside_text`, `format_time`, `checking`, `UnreadableAnswerError`.

**Produces:** `async def get_provider_status(provider: httpx2.AsyncClient) -> str`, which reads `/status`.

- [ ] **Step 1: Write the failing tests**

| Test | Assertions |
|---|---|
| `test_reports_an_outage` | `Status page of the payment provider, read at <now>`, `Status: major_outage`, `Message: ...`, `Since: <time>` |
| `test_reports_normal_operation` | `Status: operational` and no `Since` line |
| `test_accepts_a_status_it_does_not_know` | `degraded` is shown as it is |
| `test_cleans_the_text` | A message with a line break, `password=abc` and 2,000 characters |
| `test_reads_at_most_64_kb` | An endless answer is a failed check, and at most 64 KB and one chunk are read |
| `test_does_not_follow_a_redirect` | 302: `it answered with status 302`, and the target gets no request |
| `test_a_failing_page_is_a_failed_check` | Timeout, refused connection, 503, HTML, and JSON without `status` |

Run: `uv run pytest tests/test_provider_status.py`. Expected: FAIL.

- [ ] **Step 2: Implement.** Stream the answer with `aiter_raw` and `Accept-Encoding: identity`, so that a small compressed answer cannot grow in memory. Parse with a Pydantic model: `status: str`, `message: str`, `since: AwareDatetime | None`.

- [ ] **Step 3: Verify.** Same command. Expected: PASS.

---

### Task 8: The server

**Files:** Create `json_logging.py`, `source_tools/tool_server.py`, `source_tools/app.py`, `tests/test_json_logging.py`, `tests/test_source_tools_app.py`. Modify `cli.py`, `tests/test_cli.py`.

**Consumes:** the five tool functions of Tasks 4 to 7.

**Produces:**

```python
# json_logging.py
def configure_logging() -> None

# tool_server.py
class ToolServer(MCPServer):                                   # overrides call_tool

# app.py
@dataclass(frozen=True)
class Sources:
    loki: httpx2.AsyncClient
    prometheus: httpx2.AsyncClient
    provider: httpx2.AsyncClient
    deploys_connection_string: str
def create_app(sources: Sources, token: str) -> Starlette
```

- [ ] **Step 1: Write the failing tests.** Through a real MCP client over `ASGITransport`, at `http://source-tools:8000/mcp`, with mock sources:

| Test | Assertions |
|---|---|
| `test_offers_exactly_five_read_only_tools` | The five names; `read_only_hint` is true, a description is present and `output_schema` is `None` for each; no resources or prompts |
| `test_each_tool_answers` | Each tool returns its first line as text |
| `test_refuses_a_missing_or_wrong_token` | No header, a wrong token, `Basic` and a non-ASCII value: 401, for `/mcp` and for an unknown path |
| `test_health_needs_no_token` | 200 while every source is down |
| `test_refuses_an_unexpected_host_or_origin` | With the token: 421 and 403 |
| `test_a_refused_argument_says_what_is_allowed` | An unknown service, a time without a zone, 25 hours, and a search text with a NUL, with a line break, empty or of 201 characters: an error starting `Refused: ` that names the argument or the rule |
| `test_a_failed_source_is_an_error` | The text starts with `Could not check the logs` |
| `test_refuses_a_ninth_call` | 8 calls wait on a mock source. The ninth gives `Too many tool calls at once. Try again.` After the 8 finish, a call works |
| `test_an_unexpected_error_reveals_nothing` | A source raising `RuntimeError("secret detail")`: `Error executing tool search_logs`, without `secret detail` |
| `test_logs_each_call` | One JSON entry per call with `tool`, `outcome` and `duration_ms`. The outcomes `answered`, `refused`, `could_not_check`, `busy` and `unexpected_error` each appear. The search text, token and result are in no entry |

`test_json_logging.py`: an entry of our own and one from a library are each one line of JSON with `level`, `event` and `timestamp`, and `httpx2` requests are not logged. `test_cli.py`: `source-tools` without a token, or with an empty one, exits with 2 and names `SOURCE_TOOLS_TOKEN`.

Run: `uv run pytest tests/test_source_tools_app.py tests/test_json_logging.py tests/test_cli.py`. Expected: FAIL.

- [ ] **Step 2: Implement `json_logging.py`** in the way of `demo/src/payment_demo/logs.py`, written again because the two share no code. Set `httpx2` and `mcp` to `WARNING`: `httpx2` logs addresses with the query, and `ToolServer` already logs each call.

- [ ] **Step 3: Implement `ToolServer.call_tool`.** It refuses a call when 8 are running, instead of queueing it; times the call; logs one entry; and gives the error the client sees. For a `ToolError` whose `__cause__` is a `ValidationError`, the text is `Refused: ` and each error's argument and message, without the value. `RefusedArgumentError` gets the same prefix. For another anticipated `ToolError`, the text is the cause's own. `UnexpectedToolError` passes through unchanged.

- [ ] **Step 4: Implement `create_app`.**

- Each tool is a thin function that builds the `Period` and calls its module. Register it with `annotations=ToolAnnotations(read_only_hint=True)` and `structured_output=False`. Its docstring is the description the model reads: say what the tool answers and when to use it.
- Arguments are flat: `service`, `start: AwareDatetime`, `end: AwareDatetime | None = None`, `level`, `text`. Define their `Annotated` types in `app.py`: the SDK reads them at runtime, and Ruff would move imported ones into a type-checking block.
- `ToolServer("source-tools", log_level=None, subscriptions=False)`, then `streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(allowed_hosts=["source-tools:8000"]))`.
- The token check is a small ASGI middleware around everything except `/health`. It expects `Authorization: Bearer <token>` and uses `secrets.compare_digest` on bytes, because it raises on non-ASCII text.

- [ ] **Step 5: Add the `source-tools` command.** It reads `SOURCE_TOOLS_TOKEN`, `LOKI_URL`, `PROMETHEUS_URL` and `PROVIDER_URL`, and the demo database from the `PG*` variables. It opens the three clients, runs uvicorn on port 8000 inside them (`log_config=None`, `access_log=False`, 5 seconds to shut down), and closes them.

- [ ] **Step 6: Verify.** Run the command of step 1. Expected: PASS.

---

### Task 9: Compose, documents and acceptance

**Files:** Modify `compose.yaml`, `Makefile`, `.env.example`, `.env`, `monitoring/loki.yml` (comment), `README.md`, `CLAUDE.md`, the parent design, this task's spec, `docs/decisions/0003-tools.md`, `docs/PROGRESS.md`.

- [ ] **Step 1: Update `compose.yaml`**

- Add `x-investigator-service` with `*hardening`, `build: .`, `image: incident-investigator:local`, `read_only: true`, `init: true` and `*log-limit`. Rename `x-demo-http-healthcheck` to `x-http-healthcheck`, since both use it.
- `source-tools`: command `source-tools`, networks `default` and `monitoring`, `restart: unless-stopped`, the HTTP healthcheck, no `depends_on`, no port. Environment: `SOURCE_TOOLS_TOKEN`, `LOKI_URL: http://loki:3100`, `PROMETHEUS_URL: http://prometheus:9090`, `PROVIDER_URL: http://provider:8000`, `PGHOST: demo-postgres`, `PGUSER: investigator_reader`, `PGDATABASE: demo`, `PGPASSWORD: ${DEMO_READER_PASSWORD:?add it to .env, see .env.example}`.
- `migrate`: profile `setup`, command `migrate`, `restart: "no"`, waits for a healthy `postgres`, with the investigator's `PG*` variables.
- `demo-postgres`: add `DEMO_READER_PASSWORD`, and mount the files as `1-schema.sql` and `2-reader.sql`, with a comment that they run in alphabetical order.
- Correct the comments that say only Prometheus is on both networks and only monitoring services reach Loki.

- [ ] **Step 2: Update the `Makefile` and `.env.example`.** Both new names join `PASSWORDS` and `.env.example`, each with one line of explanation. `up` runs `docker compose run --rm migrate` between its two steps. Run `make lint`. Expected: passes.

- [ ] **Step 3: Start it with the old `.env`** (acceptance 2). Run `make up`. Expected: it stops and names a missing variable. Append both values without printing them, and run `make up` again. Expected: every service healthy and the `evidence` table present. A third run changes nothing.

- [ ] **Step 4: Add the reader to the existing demo database** (acceptance 5). Note the number of deploys and the oldest order, call `list_deploys` and see it fail, then run the README's command:

```bash
docker --context default compose exec -T demo-postgres \
  psql -U demo -v ON_ERROR_STOP=1 --single-transaction -f /docker-entrypoint-initdb.d/2-reader.sql
```

Expected: the deploys and the order are still there, and `list_deploys` answers. After `make record-deploy SERVICE=payments VERSION=1.4.3` it shows the new deploy.

- [ ] **Step 5: Run the other acceptance items** and note each result for the PR. Make the calls from a script in the scratchpad, mounted into a throwaway container of `incident-investigator:local` on the Compose network, with the token passed by environment variable name.

| Items | How |
|---|---|
| 3 | At least 5 minutes after the last outage, call all five tools |
| 4, 6 | `make break-provider`, wait 90 seconds, call the four tools, and compare `get_request_metrics` with Grafana's Explore for the same steps. Then `make restore-provider`. This is the first run of the metric queries during an outage |
| 7 | Stop `loki`, `prometheus`, `provider` and `demo-postgres` one at a time. Each time, call all five tools, note the durations, check that `source-tools` is healthy, and start the service again |
| 8 | Stop `alloy`, wait 60 seconds, call both log tools for the time after the stop and for a period that includes it. Start it again |
| 9 | As `investigator_reader` in the running database: `INSERT INTO deploys` and `SELECT` from `orders` are refused |
| 10 | `docker inspect`: user, `ReadonlyRootfs`, no ports, and the names of the environment variables without `POSTGRES_PASSWORD`. From `provider`, a request without the token gets 401 |
| 11 | Save one row with `save_evidence` in a throwaway container that has the investigator's `PG*` variables; `make down && make up`; read it back |

The outage and the stopped services fire real alerts in Alertmanager. That is expected, and they are sent nowhere.

- [ ] **Step 6: Update the documents** listed in the spec, and write the table [Changes to the spec](#changes-to-the-spec) into the spec. Correct its "Not tried" note with what step 5 showed. Tick task 4 in `docs/PROGRESS.md`.

- [ ] **Step 7: Final check.** Run `make check && git add -AN && uv run pre-commit run --all-files`. Expected: all pass, gitleaks included.

- [ ] **Step 8: Report that the work is ready, with the acceptance results, and wait for the user's approval.** Do not commit before it.

---

### Task 10: Pull request (after approval)

- [ ] **Step 1: Commit**, each with the attribution line the session gives:

1. `docs: add evidence and source tools spec and plan`
2. `feat: add evidence storage and source tools` (code, tests, configuration, documents, task 4 ticked)

- [ ] **Step 2: Check a fresh clone** (acceptance 1). Clone the branch into the scratchpad and run `make install && make check`. Expected: passes. Delete the clone.

- [ ] **Step 3: Rebase on `origin/main`, push, and open the PR** with what was added and each acceptance result.

- [ ] **Step 4: Review.** Run `/clean-code:review <pr> --fix`, rerun `make check` and any affected acceptance item, then commit all fixes as one commit and push. No findings means no commit.

- [ ] **Step 5: Report the PR link and stop.** Do not merge until told to.
