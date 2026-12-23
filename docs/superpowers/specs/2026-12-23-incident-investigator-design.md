# Incident Investigator: design

Status: approved on 2026-12-23
Date: 2026-12-23

Items marked **(my call)** were chosen by the author of this document, and approved by the project owner with the rest of it. They are the first things to revisit if something does not work.

## 1. Intent

Incident Investigator receives an alert, investigates the live system with several AI agents in parallel, and gives the on-call engineer a likely cause backed by evidence. If an agent fails or invents something, it says so instead of guessing.

**Why it exists.** It is a portfolio project, shown on GitHub and in a CV. It must be built to production standards and follow best practice for AI agent systems. It must not be a toy.

**Who it serves.** The engineer on duty, in the first minutes of an outage. In practice, also the interviewer or engineer who clones the repo and wants to see it work.

**What makes it different.** It is honest under failure: every claim links to evidence, and every gap is reported.

## 2. Goals, non-goals and anti-goals

**Goals**

- Investigate a real running system, started by a real alert.
- Show a planner, parallel workers and a judge working together in LangGraph.
- Show what happens when a worker times out, stays down, or invents evidence.
- Measure accuracy on known incidents, including misleading ones.
- Start with one documented command on a laptop with Docker.

**Non-goals**

- Fixing anything automatically. A human decides.
- Replacing monitoring tools. It starts from their alerts.
- Supporting many vendors. There is one logs source and one metrics source.
- A chat interface or custom dashboard.
- Multiple tenants, user accounts or high availability.

**Anti-goals: these make it a failure even if it runs**

- It states a wrong cause with high confidence.
- It hides that a source could not be checked.
- The README claims production use, or results that were not measured.
- The demo works only on the author's machine.

## 3. Terms

| Term | Meaning |
|---|---|
| **Alert** | The message from the monitoring tool that starts everything |
| **Investigation** | One run, from alert to report |
| **Hypothesis** | A possible cause that can be checked |
| **Task** | One question given to one worker |
| **Evidence** | Raw data returned by a source, stored unchanged with an ID |
| **Finding** | A worker's claim, citing evidence |
| **Gap** | Something that could not be checked, and why |
| **Report** | The final answer: cause, confidence, evidence and gaps |

## 4. What the user sees

1. A fault is started in the demo payment system, for example "the payment provider goes down".
2. Failures rise, the monitoring tool raises an alert, and it calls the investigator.
3. A few minutes later a report is ready:

> **Likely cause:** payment provider outage, started 19:50.
> **Confidence:** medium
> **Evidence:** 412 "provider did not respond" errors from 19:50 [E3]; error rate rose from 0.4% to 12% at 19:50 [E7]
> **Ruled out:** the 19:30 deploy, because payments succeeded for 20 minutes after it [E5]
> **Could not check:** the provider's status page (timed out after 3 attempts)
> **Suggested next step:** check the provider's status page before switching provider

A report has one of two outcomes: **likely cause found** or **inconclusive**. An inconclusive report still lists the evidence, the gaps and what a human should check next.

## 5. The two systems

The repo holds two separate things. The investigator must not depend on the demo system's code.

### 5.1 Demo payment system

This is the patient. It runs in Docker Compose:

- a checkout service and a payments service, with a PostgreSQL database
- a fake payment provider with its own status page
- a traffic generator, so there is always activity to measure
- a deploy history, readable over HTTP
- Prometheus for metrics, Alertmanager for alerts, Loki for logs and Grafana to view them **(my call: widely used, open source and free to run locally)**

It can be broken on purpose, by command. The first live faults **(my call)**:

1. The payment provider is down.
2. A deploy cuts the database connection pool.
3. The database becomes slow.
4. A harmless deploy happens just before a provider outage. This is the misleading case.
5. The payments service runs out of memory and keeps restarting.

### 5.2 Investigator

A Python service with two entry points that use the same core:

- **Webhook:** receives alerts from Alertmanager. It checks a shared token, stores the alert, answers immediately and investigates in the background. One outage gets one investigation (see below).
- **Command line:** investigates an alert file, shows a report, or replays a recorded incident.

**What counts as one outage (my call).** Alertmanager groups related alerts for the demo system, and each group gets one investigation. Alerts that join the group later are recorded with it but do not restart it. Repeats are ignored until the group is resolved. If it fires again after that, a new investigation starts.

**Without a model (my call).** Replaying a recorded incident uses saved model responses as well as saved source data, so a visitor without Ollama or a suitable GPU can see a full run, including a failed worker. Replay can also call a real model, which the evaluation does. Live investigations always need a model.

Reports are stored, and can be read through the command line and an HTTP endpoint. Slack delivery is optional and comes in the last stage **(my call)**.

## 6. The agent pipeline

```
alert -> planner -> workers (parallel) -> citation check -> synthesizer -> citation check -> judge -> report
                      ^  ^                      |               ^                |             |
                      |  +-- rejected task -----+               +- bad draft ----+             |
                      +------------------ tasks to repeat or add ------------------------------+
```

| Step | Input | Output | Uses an LLM |
|---|---|---|---|
| **Planner** | Alert, list of available workers | Hypotheses, and tasks for the workers | Yes |
| **Workers** | One task each | Findings with citations, or a gap | Yes, with read-only tools |
| **Citation check** | Findings, then the draft report | Accepted items and citation errors | No, plain code |
| **Synthesizer** | Accepted findings and gaps | Draft report | Yes |
| **Judge** | Draft report, cited evidence | Accept, tasks to repeat or add, or inconclusive | Yes |

**The citation check runs twice (my call).** After the workers, it catches a worker's invention and repeats only that task, once. A second rejection becomes a gap. After the synthesizer, it catches errors added while writing, and repeats only the synthesizer, once.

**The judge can ask for new tasks (my call),** not only repeats. Otherwise a cause the planner missed could never be found. New tasks count towards the same limits on rounds and tokens.

**Workers:** logs, metrics, deploys and provider status. A runbook worker is out of the first release **(my call: it adds document search without adding to the failure story)**.

**Structured output.** Every LLM step returns data checked against a schema. Output that fails the check is retried, and then treated as a failure of that step.

**Fixed queries first.** Each worker starts with a small set of standard queries for the alert, run by code. The LLM then asks for more only if it needs to. A similar project, [OpsPilot](https://github.com/seppam/opspilot), used 3.4 times more tokens without this step, for about the same accuracy.

**Narrow tools, served through MCP.** One read-only MCP server offers the four sources. Workers do not write raw database, log or metric queries. They call a few typed functions such as "search logs for this service, text and time window". This limits what a misled agent can do. It also lets the same functions run against recorded data.

**Evidence is stored by code, not by the LLM.** When a tool returns data, the code saves it and assigns the ID. A citation is an evidence ID plus an exact quote. The citation check confirms that the ID exists and that the quote appears in it, so invented evidence is caught without trusting a model. The comparison ignores surrounding quotation marks and differences in spacing, because the chosen model sometimes adds them to honest quotes.

**Root cause format.** The report names a cause category from a fixed list and the affected component, plus a plain explanation. The fixed fields make accuracy measurable.

**Confidence is limited by rules (my call).** The LLM proposes high, medium or low. Code then lowers it: a gap in a required source caps it at medium. Required sources come from a fixed table that maps each cause category to the sources needed to confirm it, so a model error cannot bypass the rule. If no citation supports the cause, the outcome is inconclusive.

## 7. Behaviour under failure

This is the centre of the project.

| Failure | Behaviour |
|---|---|
| A source times out once | Retry with backoff; the report is unaffected |
| A source stays down | The worker returns a gap; the others continue; confidence may be capped |
| The model returns a malformed tool call or answer | Retry, then the worker returns a gap |
| A worker invents evidence | The citation check rejects it; only that task runs again, with the reason; a second rejection becomes a gap |
| The synthesizer invents or misquotes evidence | The citation check rejects the draft; only the synthesizer runs again |
| Evidence is real but does not support the claim | The judge asks for more work or marks the report inconclusive |
| The judge keeps rejecting | Stop after 2 extra rounds and report inconclusive |
| Most sources are down | Inconclusive, with what a human should check |
| The planner fails | Use a default plan: every worker runs its standard check |
| The synthesizer or judge LLM fails | Report inconclusive, with verified findings and gaps listed |
| The LLM provider is down | Same as above; the report says the analysis could not run |
| The budget runs out | Stop, and report what is known, marked as cut short |
| The process crashes | On restart, unfinished investigations resume from the last saved step |

**One LangGraph constraint shapes this.** Parallel branches run in a transactional step: if any branch raises, none of that step's updates are applied. A worker must therefore never let an expected failure escape. After retries, the node's `error_handler` returns a gap as ordinary data. A test on LangGraph 1.3.6 confirmed both behaviours: without a handler the whole run failed; with one, the other workers' results were kept and only the failed worker was retried. Node timeouts work only on async nodes, so workers are async.
Sources: [parallel execution](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow), [fault tolerance](https://docs.langchain.com/oss/python/langgraph/fault-tolerance).

**Crash recovery** uses LangGraph checkpoints in PostgreSQL with `sync` durability, which saves each step before the next begins. Resumed steps can run twice, so saving evidence and sending reports must be safe to repeat.
Source: [checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers).

**Injecting worker failures.** A user can ask for a worker to time out, stay down or invent evidence, from the command line. Injection sits at the edge, around the source or model, so the real recovery code runs. It is off by default and cannot be switched on through the webhook.

## 8. Safety

- **Read-only.** The investigator has no tool that changes anything.
- **Untrusted text.** Logs, alerts and status pages may contain instructions aimed at the AI. They are passed as marked data, never as instructions. The narrow tools and the citation check limit the damage if that fails. At least one test incident contains such an attack.
- **Secrets.** Known patterns such as keys, tokens, card numbers and email addresses are removed before evidence is stored or sent to a model. Pattern matching will miss some cases, and the README must say so.
- **Configuration.** Credentials come from environment variables and are never committed.

## 9. Limits

Starting values **(my call)**, all configurable, to be adjusted after measurement:

| Limit | Value |
|---|---|
| Total time per investigation | 5 minutes |
| Attempts per source call | 3 |
| Extra rounds requested by the judge | 2 |
| Tokens per investigation | 100,000 |
| Investigations at once | 1; others wait in a queue |
| Model context per call | 8,192 tokens, set explicitly |

## 10. Measuring quality

**Recorded incidents.** Data from live faults is exported and saved with the known correct cause. The target is about 20 incidents, including variations, misleading clues, missing sources and one prompt attack.

Each recorded incident also stores the failures to inject and the expected outcome: the correct cause and the highest acceptable confidence, or inconclusive. These labels are written before the system is run on that incident, and they decide whether an inconclusive result was justified.

**What is measured**

- correct cause rate
- **confidently wrong rate**: a wrong cause with high confidence. This matters most.
- inconclusive rate, split into justified and unjustified
- tokens and duration

**Comparison.** The same incidents, with the same injected failures, run three ways **(my call)**:

- **Full system.**
- **Without verification:** no citation check, judge or confidence rules. The first draft is the answer.
- **Without recovery:** no retries, and a failed worker ends the investigation, which counts as no answer.

Each runs 3 times, because LLM output varies. Results go in the README with the model name and date, including poor ones.

**When it runs.** Normal tests use fake LLM responses, so they are fast and need no model. They run on every pull request. The measured evaluation calls the real local model and takes a long time on one GPU, so it is started by hand, and must be run when a prompt or model changes.

## 11. Engineering standards

- Python with type checking, linting and formatting, managed with `uv`
- Tests for every row of the failure table in section 7
- An automated end-to-end test: start the demo system, break it, receive a report
- GitHub Actions on every pull request
- Traces through OpenTelemetry showing each step, its duration and tokens
- Prompts kept in version control, and reviewed like code
- Short decision records for the choices an interviewer would ask about
- A README with a diagram, a recording of a failed run recovering, measured results and known limits

## 12. Build order

Each stage works on its own and gets its own plan and pull requests.

1. **One incident, end to end.** Demo system, the provider outage, a real alert, the full pipeline and a stored report. Includes the citation check, time and token limits, and basic tracing.
2. **Failure handling.** Every row of section 7, failure injection, crash recovery and Langfuse.
3. **Measurement.** Recording and replay, the remaining faults, about 20 incidents and the comparison.
4. **Presentation.** README, recording, decision records and optional Slack delivery.

## 13. Model

**Decided by the owner:** models run locally through Ollama for now.

**Default model (my call):** `qwen3.5:9b`, with thinking turned off. The code depends on LangChain's common chat model interface, so another model or provider is a configuration change.

A quick test on 2026-12-23, on an RTX 4070 Laptop GPU with 8 GB of memory:

| Check | Result |
|---|---|
| Fits on the GPU with an 8,192-token context | Yes, 6.5 GB in use |
| Structured output with an exact quote from a 100-line log | Valid in 5 of 5 calls that were checked |
| Tool call with correct arguments | Yes, 1 of 1 |
| One call with 2,100 tokens in and 100 out | 3.5 seconds |
| Four such calls sent together | 14 seconds, processed one after another |

This shows the model is workable. It does not show that it reasons well about incidents; section 10 measures that.

**What this means for the design**

- **Workers run in parallel, but their model calls queue.** Ollama handles one request at a time by default on this hardware. Source calls still overlap. `OLLAMA_NUM_PARALLEL` raises the limit, but needs more memory.
- **Time spent waiting for the model is not a worker failure.** Timeouts on source calls are separate from timeouts on model calls, and model timeouts must allow for the queue.
- **Set the context size explicitly.** Ollama defaults to 4,096 tokens on GPUs with less than 24 GB.
- **Tools must return little data.** Each returns counts and a few sample lines, within a size limit, not whole logs.
- **A small model makes more mistakes.** This makes the citation check and the confidence rules more important.

Sources: [concurrency](https://github.com/ollama/ollama/blob/main/docs/faq.mdx), [context length](https://github.com/ollama/ollama/blob/main/docs/context-length.mdx).

## 14. Technology

| Area | Tool |
|---|---|
| Language | Python 3.14 |
| Agents | LangGraph 1.3 |
| Model access | Ollama, through `langchain-ollama` |
| Tools for the agents | MCP, one read-only server |
| Webhook and API | FastAPI, Uvicorn |
| Data checks and settings | Pydantic, `pydantic-settings` |
| HTTP calls | httpx |
| Database | PostgreSQL, psycopg 3, SQLAlchemy 2, Alembic |
| Command line | Typer |
| App logs | structlog |
| Agent tracing | OpenTelemetry, viewed in Langfuse |
| Demo system monitoring | Prometheus, Alertmanager, Loki, Grafana |
| Tests | pytest, `pytest-asyncio`, Testcontainers |
| Code quality | uv, Ruff, ty |
| Running it | Docker Compose |
| Automated checks | GitHub Actions |

The demo payment system uses Python, FastAPI and PostgreSQL too.

- **Langfuse is optional at startup,** because self-hosting it adds 7 containers. The investigator must work without it.
- **PostgreSQL holds the investigation queue,** since only one investigation runs at a time.
- **Accuracy is scored by our own code,** because every recorded incident has a known answer.

**Left out:** Redis, Celery and Kafka as a queue, Kubernetes, a vector database, LangSmith (self-hosting needs an Enterprise plan), LiteLLM (LangChain already allows switching models), DeepEval and Tempo.

**Tested on Python 3.14.10:** the Python libraries install together, and a small LangGraph and Ollama run works. **Not yet run:** the MCP server, Langfuse, the monitoring containers, and saving progress to PostgreSQL. Stage 1 must prove all of these except Langfuse, which arrives in stage 2.

## 15. Similar projects

| Project | Relation to this one |
|---|---|
| [HolmesGPT](https://github.com/HolmesGPT/holmesgpt) | A mature incident agent with many integrations |
| [OpenSRE](https://github.com/Tracer-Cloud/opensre) | A reliability agent for CI and production |
| [OpsPilot](https://github.com/seppam/opspilot) | The closest: a LangGraph portfolio project with a demo stack, cited evidence and an evaluation |

What sets this project apart is parallel specialist workers, a separate judge, and visible, measured behaviour when a worker fails. The README should lead with these and credit similar work.

## 16. Left to the builder

- Folder and module structure
- How logs are shipped to Loki
- Exact prompts, schemas and list of cause categories
- Internals of the demo services, as long as they stay small
- Alert thresholds and traffic levels
