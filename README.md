# incident-investigator

Multi-agent incident investigator built with LangGraph: a planner, parallel workers and a judge find the likely cause of an outage, even when a worker fails.

**Status:** the foundation, the demo payment system, its monitoring, the source tools, the investigation itself and the webhook that starts it exist: a small shop under constant traffic whose payment provider can be broken on command, an alert that fires when orders fail, read-only tools that answer questions about it, and an investigator that receives the alert and stores a report with a likely cause, its evidence and what could not be checked. A failed investigation is not tried again yet, and one that a restart interrupts is not resumed. See the [design](docs/superpowers/specs/2026-12-23-incident-investigator-design.md) and the [progress list](docs/PROGRESS.md).

## Prerequisites

- Linux with an NVIDIA GPU. The default model needs about 6.5 GB of GPU memory.
- NVIDIA driver and [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- Native Docker Engine with Compose. Docker Desktop cannot give containers the GPU on Linux.
- [uv](https://docs.astral.sh/uv/) 0.14.0 and make
- About 25 GB of free disk

## Start

```bash
make install   # dependencies and git hooks
make check     # lockfiles, format, lint, Compose file, types, tests and alert rules; needs a running Docker Engine
make up        # start every service, update the tables (LangGraph's checkpoints too), and check the model runs on the GPU
```

The first `make up` downloads the model (6.6 GB) and writes random passwords to `.env`. Later starts reuse both.

If your `.env` is older than a service that needs a password, `make up` stops and names the missing one. Add it once:

```bash
echo "DEMO_POSTGRES_PASSWORD=$(openssl rand -hex 24)" >> .env
echo "DEMO_READER_PASSWORD=$(openssl rand -hex 24)" >> .env
echo "GRAFANA_ADMIN_PASSWORD=$(openssl rand -hex 24)" >> .env
echo "SOURCE_TOOLS_TOKEN=$(openssl rand -hex 24)" >> .env
echo "WEBHOOK_TOKEN=$(openssl rand -hex 24)" >> .env
```

If your demo database is older than `DEMO_READER_PASSWORD`, it also needs the user that password belongs to. Until you add it, `list_deploys` returns an error. Add it once, after `make up`; orders and deploys are kept:

```bash
docker --context default compose exec -T demo-postgres \
  psql -U demo -v ON_ERROR_STOP=1 --single-transaction -f /docker-entrypoint-initdb.d/2-reader.sql
```

| Command | Does |
|---|---|
| `make format` | Formats and fixes lint findings |
| `make build` | Builds the investigator image |
| `make logs` | Follows the service logs |
| `make down` | Stops the services and keeps their data |

Only Grafana publishes a port, on this machine alone: `127.0.0.1:3000`. To open the database, run `docker --context default compose exec postgres psql -U investigator`.

## The demo payment system

Something real to investigate, in [`demo/`](demo). It shares no code with the investigator.

```
traffic -> checkout -> payments -> provider (a fake third party with a status page)
               |
               +--> demo-postgres
```

Traffic places 2 orders a second. During an outage the provider stops answering charges, so orders fail, payments logs `provider did not respond`, and the provider's status page reports the outage.

| Command | Does |
|---|---|
| `make break-provider` | Starts an outage |
| `make restore-provider` | Ends it |
| `make record-deploy SERVICE=payments VERSION=1.4.2` | Adds a deploy of `checkout` or `payments` to the deploy history. Nothing restarts |

Orders pile up while the demo runs, about 170,000 a day. To start over, run `make down`, then `docker --context default volume rm incident-investigator_demo_postgres_data`.

## Monitoring

```
checkout, payments --metrics--> prometheus --alerts--> alertmanager --webhook--> investigator
checkout, payments --logs--> docker-proxy --> alloy --> loki
```

| Alert | Fires when |
|---|---|
| `OrdersFailing` | More than 5% of orders fail, for 45 seconds |
| `ServiceDown` | Prometheus cannot read checkout, payments or a monitoring service, for 1 minute |
| `AlertsNotDelivered` | Alertmanager gave up delivering an alert to the investigator in the last 10 minutes |

To look around, open <http://127.0.0.1:3000> and log in as `admin` with `GRAFANA_ADMIN_PASSWORD` from `.env`. **Explore** queries metrics and logs, for example `{service="payments"} | detected_level="error"`. **Alerting** shows the active alerts. Grafana keeps the password its volume was created with.

The provider's own metrics and logs are never collected, because it plays a third party. Metrics and logs are kept for 7 days.

Alerts about checkout and payments go to the investigator. Alerts about the monitoring itself start nothing, because the source tools cannot look at it. Grafana shows them.

## The source tools

The service `source-tools` gives the investigator its only view of the live system, over MCP. The tools can only read.

| Tool | Answers |
|---|---|
| `count_log_events` | Which log events a service wrote, with level and count |
| `search_logs` | How many lines match a level or text, and the 10 oldest |
| `get_request_metrics` | Requests per second, percentage failed and average duration, in up to 10 steps |
| `list_deploys` | The deploys of both services, newest first |
| `get_provider_status` | What the provider's status page says now |

A source that cannot be checked is an error that says so, never an empty answer. The service publishes no port, and every request needs `SOURCE_TOOLS_TOKEN`.

**Secrets are removed by pattern, so some are missed.** Known formats are replaced with `[secret removed]` before a tool answers: values of fields named like password, passphrase, secret, token or API key (as JSON, `key=value` or `key: value`), passwords in URLs, `Authorization` and cookie headers, bearer tokens, JSON web tokens, private key blocks, and the keys of AWS, GitHub, Slack and Stripe. A secret in another format, or a private key printed over several log lines, is not recognized. A plain lower-case word after `token:` or `Bearer` is kept, because it usually says what went wrong, as in `invalid token: expired`.

## Investigate an alert

After `make up`, an outage is investigated without another command:

```bash
make break-provider
make report           # the report about the newest alert, a few minutes later
make restore-provider
```

`make report` never shows an older report. While the newest investigation waits or runs, or if it failed, it says so and fails. The alerts of one outage get one investigation. An alert that joins after it has started is stored but not investigated.

To investigate an alert by hand:

```bash
make investigate ALERT=OrdersFailing SERVICE=checkout SUMMARY="100% of orders are failing" STARTED_AT=2026-12-24T10:02:30Z
```

`STARTED_AT` is optional and defaults to now. The report goes to standard output and the log to standard error. An inconclusive report is a success. Without a report, for example because PostgreSQL is down, the command fails. One investigation runs at a time, so it first waits for a running one.

```
planner -> logs, metrics, deploys, provider status -> synthesizer -> judge -> report
```

This is an unedited report from a real run during `make break-provider`:

```text
Likely cause: provider outage (provider). Confidence: high
The payment provider is experiencing a major outage and is not responding to charge requests, causing the checkout service to fail orders.

Alert: OrdersFailing, checkout, started 2026-12-24T10:02:30.925Z

Evidence:
- The payment provider failed to respond for the affected orders. (logs)
  [E192] "130 x error: provider did not respond"
  [E194] ""event": "provider did not respond""
- The payment provider is currently experiencing a major outage. (provider status)
  [E187] "Status: major_outage"
- Charge requests are not being processed by the provider. (provider status)
  [E187] "Message: Charge requests are not being processed."
- The outage has been active since 2026-12-24T10:01:37.180Z. (provider status)
  [E187] "Since: 2026-12-24T10:01:37.180Z"

Other findings:
- Checkout service recorded 130 failed orders during the incident window. (logs)
  [E190] "130 x error: order failed"
  [E193] "130 lines match; the 10 oldest follow"
- The failures were caused by HTTPStatusError events in the checkout service. (logs)
  [E193] ""error": "HTTPStatusError""
  [E194] ""event": "provider did not respond""
- The duration of the failed requests was approximately 2000ms. (logs)
  [E193] ""duration_ms": 2011"
  [E194] ""duration_ms": 2002"
- The checkout service experienced a sudden increase in request failures starting at 10:01:12.665Z, with 73.5% of requests failing. (metrics)
  [E189] "2026-12-24T10:01:12.665Z to 2026-12-24T10:02:43.969Z: 2.0 requests/s, 73.5% failed"
- The payments service also saw a spike in failures at the same time, with 72.9% of requests failing. (metrics)
  [E191] "2026-12-24T10:01:12.665Z to 2026-12-24T10:02:43.969Z: 2.0 requests/s, 72.9% failed"
- Failed payment requests averaged 2004 ms in duration, indicating a potential timeout or backend issue. (metrics)
  [E191] "average 2 ms when succeeded, 2004 ms when failed"
- The status page indicates a known issue affecting the payment gateway. (provider status)
  [E187] "Status: major_outage"

Checked, no problem found: deploys

Could not check:
- 1 finding was dropped, because a citation in it failed the check (metrics)

Next step: Confirm the outage with the provider before switching to another one.
Investigation: cd4f588a-fd7c-4810-9733-dde7a7605e63
```

**What the report can and cannot be trusted for:**

- Every quote was found word for word in the stored evidence, by code.
- Every finding is in the report, also one that contradicts the cause, and so is everything that could not be checked.
- Code sets the confidence from the sources behind the cause. High needs at least two sources that were fully checked. No model can raise it.
- The judge is a model and **misses some wrong details**, mostly in times: in a small trial it called a finding with a wrong duration true 3 times out of 8. Compare a statement with the quote below it before you rely on it.
- **It does not name a stopped service as the cause**, because that looks the same as broken monitoring. `ServiceDown` names the service. The report should be inconclusive and list what could not be read.
- Accuracy has not been measured yet.

## Use another model

Set `OLLAMA_MODEL` in `.env` to any model from the [Ollama library](https://ollama.com/library), then run `make up` again. It must fit fully in GPU memory.

## If the GPU check fails

Ollama falls back to the CPU without an error, so `make up` fails unless the model is fully on the GPU. Check in this order:

1. **CUDA on the host.** `python3 -c "import ctypes; print(ctypes.CDLL('libcuda.so.1').cuInit(0))"` must print `0`. `nvidia-smi` can work while this fails. If it prints anything else, reboot.
2. **The Docker context.** The Makefile uses `default`, the native engine. Check that `DOCKER_CONTEXT` is not set to something else.
3. **GPU memory.** `nvidia-smi` shows what is using it, and `ollama ps` shows models loaded by an Ollama installed on the host.
