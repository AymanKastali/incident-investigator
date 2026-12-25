# Task 7, Webhook: design

Draft of 2026-12-24, waiting for approval. Parent: [incident investigator design](2026-12-23-incident-investigator-design.md). Builds on [monitoring](2026-12-24-monitoring-design.md) and [synthesizer, judge and report](2026-12-24-synthesizer-judge-report-design.md).

## Goal

When the provider goes down, a stored report appears without anyone typing a command. This completes stage 1.

**Done when** every item under [Acceptance](#acceptance) has been run and passes.

**Not in this task:** any retry of an investigation, the planner fallback and failures triggered on purpose (8); time and token limits per investigation, and resuming one after a crash (10); traces (11); moving the other passwords to files (16).

**It has failed if** an alert is lost without a trace, one outage starts an investigation for each of its alerts, a request without the token stores anything, or an investigation that ended without a report looks finished or still running.

## Overview

```
prometheus -> alertmanager --POST /alerts--> investigator: check token, store, answer 202
                                                  |
                                             PostgreSQL (alerts, investigations)
                                                  |
                              investigator: run the oldest waiting one -> report
```

The Compose service `investigator` now runs all the time with a new command, `serve`. One process does two things: it answers the webhook, and it investigates in the background.

**PostgreSQL is the queue**, as [decided earlier](../../decisions/0003-tools.md). The webhook answers only after the alerts are stored, so an alert that was accepted survives a restart.

## Alertmanager

```yaml
route:
  receiver: none
  routes:
    - receiver: investigator
      matchers: ['service=~"checkout|payments"']
      group_by: []
      group_wait: 30s
      group_interval: 30s
```

| Setting | Why |
|---|---|
| `group_by: []` puts every alert of this route in one group | The route covers one system, whose parts fail together. A stopped `payments` fires `OrdersFailing` for checkout and `ServiceDown` for payments. No label they share says so |
| `group_wait: 30s`, the default, written down because we rely on it | Those two alerts fire about 15 seconds apart, so they arrive together |
| `group_interval: 30s` instead of 5 minutes (changed 2026-12-25) | Alertmanager compares a group with what it last sent only once per interval. When `payments` stopped twice within 5 minutes, the second outage looked unchanged and was never investigated. An alert needs at least 45 seconds to fire again, so a check now always falls in between |
| Only checkout and payments | This answers the question that task 3 left open. The source tools cannot look at a monitoring service, so an investigation of one would find nothing. If Loki is down during an outage, the report already shows a gap |
| `send_resolved: false` | The end of an alert starts nothing |
| `timeout: 10s` | By default there is none, and a request that hangs would block the retry |

The repeat interval stays at its default of 4 hours. Alerts for monitoring services still go to the receiver `none`, and are visible in Grafana.

**Delivery.** Alertmanager tries again when the investigator cannot be reached or answers 5xx. After a 4xx it stops, but tries the group again at the next `group_interval`, 30 seconds later.

**A failed delivery fires an alert.** Without one, a wrong token would mean that no outage is ever investigated and nobody notices. Prometheus already reads the metric:

| Alert | Fires when |
|---|---|
| `AlertsNotDelivered`, `service: alertmanager` | A webhook delivery failed for good in the last 10 minutes |

It goes to `none`, because it cannot be delivered either, so it shows in Grafana. If the investigator cannot be reached, it fires after about 30 seconds, when Alertmanager gives up the first delivery, because `group_interval` also limits how long one delivery may take. A short restart of the investigator during an alert can therefore fire it. The group is sent again 30 seconds later, so the alert is not lost.

## The webhook

`POST /alerts` and `GET /health`, with FastAPI, as in the parent design. No port is published.

| Request | Answer |
|---|---|
| Missing or wrong token | 401, before the body is read |
| Not a valid notification | 422 |
| The database fails | 503, so that Alertmanager tries again |
| Alerts stored, or known already | 202 |
| `GET /health` | 200 while the process runs, without a token |

- **The token check is the one that `source-tools` has**, moved to a shared module. It compares in constant time and covers every path but `/health`. It is needed because the demo shares the network `default` with the investigator, so the provider could otherwise send false alerts.
- FastAPI's documentation pages are off.
- **Validated:** at least one alert, and for each its fingerprint, start time, `alertname`, `service` and `summary`. Everything else is ignored, `status` included: an alert delivered late may have ended, and still deserves an investigation.
- **Texts are cleaned before they are stored**, with the same function as log lines. That removes known secrets.
- One log line per notification: the investigation's ID and how many alerts were new. No labels or texts.

### One investigation per outage

An alert is identified by its fingerprint and its start time. Alertmanager's `groupKey` cannot be used for this, because it is the same for every outage.

| The notification holds | Result |
|---|---|
| Only unknown alerts | A new investigation, waiting |
| At least one known alert | The new ones join its investigation. No new one |
| Only known alerts, such as a retry or the 4-hour repeat | Nothing changes |

The primary key makes this safe when two identical requests overlap: the second fails as a whole with 503, and its retry finds the alert.

An alert that joins before the investigation starts is part of it. One that joins later is stored and logged, but **not investigated**. The parent design allows one investigation per group.

### What is investigated

An investigation still gets one alert: the one that started first. Its summary also names the others:

> 100% of orders are failing. Also firing: ServiceDown (payments): Prometheus cannot read payments.

So the graph, the prompts and the report stay as they are.

A stopped `payments` or `checkout` still starts an investigation, but since 2026-12-25 a stopped service is not a cause the report can name. The alert already names it.

## Storage

Two new tables, created by Alembic migration `0003`:

| Table | Columns |
|---|---|
| `alert_investigation` | `id` (UUID, also the ID of the report), `status`, `received_at` |
| `received_alert` | `fingerprint` and `starts_at` (together the primary key), `investigation_id`, `name`, `service`, `summary` |

| Status | Means |
|---|---|
| `waiting` | Stored, not started |
| `running` | Started |
| `finished` | There is a stored report, inconclusive included |
| `failed` | There is no report. The log has the reason |

Runs of `make investigate` are not in these tables. Their report is printed directly.

## The background run

1. At the start, every `running` row becomes `failed`, with a log entry that names it. The process that ran it is gone. Task 10 resumes it instead.
2. Take the oldest waiting investigation, mark it `running`, run it, and mark it `finished` or `failed`.
3. With nothing waiting, sleep until the webhook has stored something.

- **Each investigation opens its own connections**, with the code that `make investigate` uses. One that lives for days would not survive a restart of PostgreSQL.
- **An investigation that fails does not stop the next one.** The log gets the type of the error only.
- **If the background run itself fails**, for example because PostgreSQL is down when it marks a row, the whole process ends with exit code 1 and Docker restarts it. Otherwise the webhook would keep accepting alerts that nobody investigates.

**One at a time, `make investigate` included.** During an outage, a manual run would now meet the automatic one. Two processes at once share the GPU, and the time one spends waiting for the other would count against its model calls. So an investigation first takes a PostgreSQL advisory lock, and a second one waits. The lock is taken before the incident period is set, so that waiting does not make the period too short. PostgreSQL releases it when the process dies.

## Reading the report

`make report` prints the report of the newest investigation that an alert started.

| Newest investigation | Output | Exit code of the command |
|---|---|---|
| Finished | The report | 0 |
| Waiting, running or failed | One sentence that says so, with its ID, on standard error | 1 |
| None yet | One sentence, on standard error | 1 |
| Unknown, because the database cannot be read | One sentence with the type of the error, on standard error | 1 |

It never shows an older report in place of a missing one, because that would look like the answer to the current outage.

## Compose

- **`investigator`** is a normal service: `serve`, restart policy, healthcheck. `make investigate` still starts a separate container from it, now with `--no-deps`, so that it cannot start a stopped database and hide that failure.
- **`migrate` runs before it**, through `depends_on` with `service_completed_successfully`. The profile and the extra step in `make up` go away, and a plain `docker compose up` works too.
- **A new network, `alerts`**, with only Alertmanager and the investigator, and no way out. On the `monitoring` network, the process that talks to the model could read Loki directly and go around `source-tools`. What remains: it can reach Alertmanager, which accepts silences without a login. Our code never calls it, and the model cannot make requests.
- **`WEBHOOK_TOKEN`**, new in `.env`. Alertmanager does not read environment variables in its configuration, so it gets the token as a file: a Compose secret whose source is that variable. The investigator reads the variable, like its other settings, until task 16.

## Tests

In `make check`:

- **Webhook:** each row of its answer table. A refused request stores nothing. `/docs` and `/openapi.json` do not exist. Secrets and control characters are removed before storing. A database error is logged by type, without its address.
- **Grouping**, against a real PostgreSQL: each row of the table; the same alert with a new start time; two identical notifications at once give one investigation.
- **Background run:** the oldest first; one at a time; a failed one does not stop the next; one stored while another runs is run after it; an interrupted one becomes `failed`; an error in the run itself ends the process.
- **Lock:** a second investigation starts only after the first, and also when the first fails.
- **From notification to report:** a real Alertmanager payload, posted to the app, ends in a stored report, with the fake model and source tools.
- **`make report`:** each row of its table.
- **Migration:** `0003` keeps existing evidence and reports.
- **Alertmanager:** `amtool config routes test` for an alert of checkout, payments and Loki.
- **Alert rule:** `AlertsNotDelivered` is silent without failures, fires after one and clears.

## Acceptance

On the running stack:

1. `make check` passes on a fresh clone.
2. `make up` on the existing database adds both tables, keeps evidence and reports, and ends with every service healthy. A second run replaces no container. On empty volumes, under another project name, `migrate` and `investigator` also start in the right order.
3. **`make break-provider` and nothing else:** a stored report, shown by `make report`. Record the time from the outage to the alert, to the start and to the report. Three times, with a restore in between.
4. In each of those outages exactly one investigation is started.
5. `payments` stopped: one investigation, with both alerts in it. The report is inconclusive.
6. Loki stopped, with no outage: `ServiceDown` fires and starts nothing.
7. `make investigate` during an automatic run waits, and both end with a report.
8. The investigator stopped during an outage: `AlertsNotDelivered` fires. After it starts again, the alert arrives and is investigated.
9. PostgreSQL restarted while nothing runs: the next alert is investigated.
10. The investigator restarted during a run: that investigation is `failed`, `make report` says so, and the next alert is investigated.
11. From another container on `alerts`, a wrong token gets 401. From the demo's containers and from Loki's, the investigator cannot be reached through `alerts`. From the investigator, Loki cannot be reached.
12. No password, token or address in the investigator's log of all these runs.

Where the model decides, the result is recorded as it was, including inconclusive reports.

## Documents to update in the same pull request

- Parent design: what counts as one outage, and that a late alert is stored but not investigated.
- `docs/decisions/0003-tools.md`: the `alerts` network, the lock, and the token as a file.
- `README.md`: the status, an outage that is investigated by itself, `make report`, the new alert, `WEBHOOK_TOKEN` for an existing `.env`.
- `CLAUDE.md`: `make report`, what `make up` does, and that `make investigate` waits for a running investigation.
- `.env.example`: `WEBHOOK_TOKEN`.
- `docs/PROGRESS.md`: tick task 7.

## Departures from best practice

| Departure | Best practice | Why it is accepted |
|---|---|---|
| The webhook and the background run share a process | A separate worker, so that load on one does not affect the other | One investigation at a time, and a few requests per outage. The queue is in PostgreSQL, so they can be split later |
| No TLS between Alertmanager and the investigator | Encrypted connections | Both are on a private network of one machine, as everywhere in this project |
| The token is an environment variable in the investigator | A secret file | The whole project does this. Task 16 changes it |
| Nothing notices a stopped investigator until an alert has to be delivered | A metric or probe that Prometheus reads | The healthcheck shows it and Docker restarts it. Reading a metric needs another library and one more shared network |

## Kept simple on purpose

No separate queue or worker service, priorities, cancelling, list of old investigations, notification when a report is ready, rate limit, limit on the size of a request (only a caller with the token gets that far), or clean-up of old rows.

## Calls made here

All for the project owner to check, the most important first:

1. **An alert that joins a started investigation is not investigated.** This follows the parent design, but it can hide a second problem that begins during a long outage.
2. **An investigation interrupted by a restart becomes `failed`** until task 10. A `make up` that replaces the container in the middle of one loses it.
3. **Alerts for monitoring services start nothing.**
4. **`make report` is added.** The task does not name it, but without it a report could only be read as JSON in the database.
5. **`AlertsNotDelivered` is added**, for the same reason as `ServiceDown` in task 3: monitoring must not fail silently.
6. **The lock across processes is added**, because automatic and manual runs can now meet.

## Tried while writing

On 2026-12-24, in throwaway containers with the pinned Alertmanager 0.35.1, Prometheus 3.17.0 and Compose 5.6.1:

| Tried | Result |
|---|---|
| Two alerts 2 seconds apart, for checkout and payments, with `group_by: []` | One notification with both |
| An alert for Loki | Not sent |
| 500 answered twice | Sent again within about a second, the third attempt accepted |
| 401 answered | No retry, `alertmanager_notifications_failed_total` rose, and the group was sent again at the next `group_interval` |
| A third alert joins | The notification repeats the two known ones, with the same fingerprints and start times |
| The token as a Compose secret from `.env` | Readable by Alertmanager's user `nobody`, and sent correctly |
| A network without a way out | Alertmanager reached the receiver |
| `up --wait` with a one-shot service that another one depends on | Exit code 0. The note in `compose.yaml` that this fails holds only when nothing depends on it |
| The rule for `AlertsNotDelivered` | Fires after a failure and clears 10 minutes later |
| The background task fails while the server runs | Cancelling the server printed the original error with its text. Asking it to stop, then raising the error, printed nothing |
| FastAPI 0.168.4 | It contains a telemetry module, which sends nothing unless an `OTEL_*` endpoint is set |
| The lock, with PostgreSQL 18.7 | The second run waits for the first. A failed or cancelled run releases it |

**Not tried:** the real alerts of the demo, and a restart of PostgreSQL.

## Measured with the demo's real alerts

On 2026-12-25, on the running stack. First, a second outage a few minutes after another was never investigated. The same sequence in two throwaway Alertmanagers, an alert that ends and fires again between two checks:

| `group_interval` | Notifications |
|---|---|
| 5 minutes, the default | 1: the second outage was missed |
| 30 seconds | 2 |

Then with 30 seconds on the running stack, two outages less than 4 minutes apart, each once:

| | `payments` stopped | Provider outage |
|---|---|---|
| Alert fired after | 51 s | 53 s |
| Investigation started after | 1 min 22 s | 1 min 24 s |
| Report ready after | 2 min 9 s | 2 min 1 s |

Each outage got its own investigation.
