# Incident Investigator: design

Approved 2026-12-23. Simplified 2026-12-24: alert grouping, tracing and replay. Changed 2026-12-24 with [task 6](2026-12-24-synthesizer-judge-report-design.md): how a conclusion is checked and who sets its confidence; and with [task 7](2026-12-24-webhook-design.md): what counts as one outage. Reasons for the main choices are in [decisions](../../decisions/).

## Goal

An alert fires. Several AI agents investigate the live system in parallel, and the on-call engineer gets a likely cause backed by evidence. If an agent fails or invents something, the report says so instead of guessing.

This is a portfolio project built to production standards. It must run on a laptop with one documented command.

**It will not** fix anything, replace monitoring tools, support many vendors, or have a chat interface or custom dashboard.

**It has failed if** it states a wrong cause with high confidence, hides a source it could not check, or claims results nobody measured.

## Example report

> **Likely cause:** payment provider outage, started 19:50. **Confidence:** medium
> **Evidence:** 412 "provider did not respond" errors from 19:50 [E3]; error rate rose from 0.4% to 12% [E7]
> **Checked, no problem found:** deploys
> **Could not check:** the provider's status page (timed out after 3 attempts)
> **Next step:** Confirm the outage with the provider before switching to another one.

If the evidence is too weak, the outcome is **inconclusive**, with what a human should check.

## The two systems

**Demo payment system.** Checkout and payments services, a database, a fake payment provider with a status page, a traffic generator and a deploy history. It is monitored by real tools and can be broken by command.

**Investigator.** Alertmanager calls its webhook, or a user runs it from the command line. It shares no code with the demo system. The webhook checks a token, stores the alert, answers at once and investigates in the background. Related alerts from one outage get one investigation: Alertmanager puts all alerts about checkout and payments in one group, and the webhook starts an investigation only for a notification without a known alert. An alert is known by its fingerprint and start time. One that joins after the investigation has started is stored but not investigated.

## Pipeline

```
alert -> planner -> workers -> citation check -> synthesizer -> reference check -> judge -> report
```

| Step | Job |
|---|---|
| **Planner** | Lists possible causes and gives each worker a question |
| **Workers** | Check logs, metrics, deploys and provider status in parallel; each returns findings or a gap |
| **Citation check** | Plain code: every quote must exist in the stored evidence |
| **Synthesizer** | Picks a cause from the checked findings and gaps, and names the findings that support it |
| **Reference check** | Plain code: every named finding must exist, and a source the cause needs must be among them |
| **Judge** | Compares the named findings and the cause with the full evidence. Accepts the draft, asks for checks to be repeated or added, or calls it inconclusive |
| **Report** | Plain code: sets the confidence, and saves every finding and every gap |

Rules:

- Code stores the exact text a tool returned, after known secrets are removed, and gives it an ID. That text is the evidence, not the raw source. A citation is that ID plus an exact quote, ignoring spacing and surrounding quotation marks.
- Each worker runs fixed queries first. The logs worker then lets the model ask for up to 2 more searches; the other sources have nothing more to ask.
- The citation check of the findings runs inside each worker, before it returns.
- Workers use a few typed, read-only tools that return small results. They never write raw queries.
- The cause is a category from a fixed list plus the affected component, so accuracy can be scored. Categories: `provider_outage`, `bad_deploy`, `database_failure`, `traffic_spike`. Components: `checkout`, `payments`, `provider`, `database`.
- **A stopped service is not a cause the investigator names** (changed 2026-12-25). `ServiceDown` already says which service stopped, and a stopped service looks the same as broken monitoring. A stopped `payments` still starts an investigation, because orders fail. Its report should be inconclusive and list what could not be read.
- No model states a confidence. Each category lists the sources needed to name it at all, and those needed for high. Code derives inconclusive, medium or high from them.
- The synthesizer names findings and does not write quotes, so it cannot invent evidence, only a reference.
- The next step is a fixed sentence per category, because a model that has read untrusted logs must not tell an engineer what to do.

## Behaviour under failure

| Failure | Behaviour |
|---|---|
| A source times out once | Retry; the report is unaffected |
| A source stays down | The worker returns a gap; the others continue |
| The model returns a malformed answer | Retry, then a gap |
| A worker invents evidence | Repeat that task once with the reason, then a gap |
| The synthesizer names a finding that does not exist | Repeat the synthesizer once, then inconclusive |
| Evidence does not support the claim | The judge asks for more work, at most 2 rounds, then inconclusive |
| The planner fails | Every worker runs its fixed queries |
| The synthesizer, judge or model is down | Inconclusive, listing checked findings and gaps |
| The time or token limit is reached | Stop, report what is known and mark it as cut short |
| The process crashes | Resume from the last saved step |

Worker failures can be triggered on purpose from the command line, never through the webhook.

Starting limits, to adjust after measuring: 5 minutes and 100,000 tokens per investigation, 3 attempts per source call, one investigation at a time.

## Safety

- The investigator cannot change anything.
- Logs, alerts and status pages are untrusted. They are passed to the model as data, never as instructions.
- Known secret patterns are removed before evidence is stored or sent to a model. This will miss some cases, and the README must say so.

## Stack

| Area | Tools |
|---|---|
| Agents | Python 3.14, LangGraph, `qwen3.5:9b` on Ollama, MCP |
| Service | FastAPI, Pydantic, httpx2, Typer, structlog |
| Data | PostgreSQL, psycopg, SQLAlchemy, Alembic |
| Monitoring | Prometheus, Alertmanager, Loki, Alloy, Grafana, and a proxy that limits access to the Docker API |
| Agent tracing | OpenTelemetry, Tempo, viewed in Grafana |
| Quality | uv, Ruff, ty, pytest, Testcontainers |
| Running it | Docker Compose, including Ollama with GPU access |

## Build order

Each stage works on its own and gets its own plan.

1. **One incident, end to end.** A provider outage triggers a real alert and produces a stored report.
2. **Failure handling.** Every row of the failure table, each with a test.
3. **Measurement.** Recorded incidents with known answers, including misleading ones and one that hides instructions to the model in a log line. The key number is how often it is confidently wrong, with and without the judge and recovery.
4. **Presentation.** README with a full example report and a recording of a failed run recovering, for readers who cannot run the model.
