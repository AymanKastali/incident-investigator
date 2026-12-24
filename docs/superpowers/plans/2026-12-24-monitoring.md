# Monitoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or superpowers:subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. **This repo overrides both skills: no commits before Task 6, and no review before the PR is open.** Load the `clean-code` skill before writing production code.

**Goal:** A provider outage in the demo fires a real alert, and the metrics and logs needed to investigate it can be queried.

**Architecture:** Checkout and payments serve their own metrics. Prometheus reads them and sends alerts to Alertmanager. Alloy reads the two services' container logs through a restricted Docker proxy and sends them to Loki. Grafana shows all of it.

**Tech Stack:** Prometheus, Alertmanager, Loki, Alloy, Grafana, wollomatic/socket-proxy, prometheus-client, Docker Compose.

**Spec:** `docs/superpowers/specs/2026-12-24-monitoring-design.md`

## Global Constraints

- Never read the provider's metrics or collect its logs. No alert text mentions the provider.
- Only Grafana publishes a port: `127.0.0.1:3000`.
- Every new service has `*hardening`, a healthcheck, `restart: unless-stopped` and the log size limit. Configuration is mounted read-only.
- Metrics are read and rules evaluated every 5 seconds. Metrics and logs are kept for 7 days.
- No order IDs or error reasons in metric labels.
- No code for later tasks: no webhook, alert grouping, query tools, Tempo or dashboards.
- Never delete the `postgres_data`, `ollama_models` or `demo_postgres_data` volumes. Never print `.env`.

**Pins** (run together on 2026-12-24, except Grafana with Alertmanager):

| Image | Digest |
|---|---|
| `prom/prometheus:v3.17.0` | `sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c` |
| `prom/alertmanager:v0.35.1` | `sha256:4e3d029e69c7f61dd53a2b31a3dc427a2b81736cffca185c0854075e07969e36` |
| `grafana/loki:3.7.11` | `sha256:4c86f2ad5003304c8da84d29da2279b04eb999d716f8089c88e4fa4a44b0781e` |
| `grafana/alloy:v1.23.0` | `sha256:b209f37fad4426ba7ce4bc9911a5b4db3d369502543558845c7d3699fd48fb74` |
| `grafana/grafana:13.4.1` | `sha256:5733544633c2af3000acf7cb689848aaa9a87f8562d15e3f27b3f0f1341263a7` |
| `wollomatic/socket-proxy:1.14.0` | `sha256:fead157c4de4092461267092be49c993c2e6dd296a54c89ed04b8c870016b045` |
| `busybox:1.37-musl` | `sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d` |

Python: `prometheus-client==0.27.0`. Older versions fail with `add_route`.

**Learned from the trial:**

- Loki's image has no shell, `wget` or health flag. Alloy's has `bash` but no `wget`. Prometheus, Alertmanager and Grafana have `wget`.
- Alloy listens on its own loopback by default, so Prometheus cannot read it without `--server.http.listen-addr=0.0.0.0:12345`.
- At startup Loki logs one `empty ring` error. It is harmless.
- `docker compose up` does not notice a changed configuration file. Recreate the service with `--force-recreate`.

## Review Focus

1. The database is down when an order arrives: it still counts as `failed`. (Task 1)
2. A failure burst of 10 seconds: no alert. (Task 2)
3. A service crashes with a message that is not JSON: the message is in Loki. (Task 5)
4. Alloy restarts: collection resumes without storing everything again. (Task 5)
5. `make down` with `.env` lost: still works, although Compose now needs a third password. (Task 4)

## Files

| File | Responsibility |
|---|---|
| `demo/src/payment_demo/metrics.py` | Measuring requests by outcome and serving the result |
| `demo/src/payment_demo/checkout.py`, `payments.py` | Modified to measure their requests |
| `demo/tests/test_metrics.py` | Tests of `metrics.py` |
| `monitoring/prometheus/prometheus.yml`, `alerts.yml`, `alerts_test.yml` | What is read; the alert rules; their tests |
| `monitoring/alertmanager.yml` | One route to a receiver that sends nothing |
| `monitoring/loki.yml` | Storage and retention |
| `monitoring/config.alloy` | Which logs go to Loki |
| `monitoring/grafana-datasources.yml` | The three data sources |
| `compose.yaml`, `Makefile`, `.env.example` | Modified to run and check it |

---

### Task 1: Metrics in checkout and payments

**Files:** Create `metrics.py`, `tests/test_metrics.py`. Modify `demo/pyproject.toml`, `demo/uv.lock`, `checkout.py`, `payments.py`, `test_checkout.py`, `test_payments.py`.

**Produces:** `metrics.RequestDurations(name: str, description: str, *, success: str, failure: str)`, with its own `CollectorRegistry`, and:
- `measure() -> ContextManager[None]`: records the duration under `failure` if the block raises anything, otherwise under `success`.
- `endpoint()`: the ASGI app from `make_asgi_app(registry)`.

- [ ] **Step 1: Add the dependency.** Run `uv add --directory demo prometheus-client==0.27.0`. Expected: `pyproject.toml` and `uv.lock` change.

- [ ] **Step 2: Write the failing tests**

`test_metrics.py` mounts `endpoint()` on a small FastAPI app and reads `/metrics`:

| Test | Assertions |
|---|---|
| `test_both_outcomes_start_at_zero` | `x_count{outcome="paid"} 0.0` and `x_count{outcome="failed"} 0.0` |
| `test_a_block_that_completes_is_a_success` | `paid` 1, `failed` 0 |
| `test_a_block_that_raises_is_a_failure` | For `HTTPException` and `RuntimeError`: `paid` 0, `failed` 1, and the error is raised again |
| `test_instances_do_not_share_counts` | Two instances with the same name can be created, and measuring with one leaves the other at 0 |

`test_checkout.py` and `test_payments.py`, through the real apps' `/metrics`:

| Test | Assertions |
|---|---|
| `test_counts_orders_by_outcome` | One paid and one failed order: `checkout_order_duration_seconds_count` is 1 for `paid` and 1 for `failed` |
| `test_counts_an_order_as_failed_when_the_database_is_down` | With the unreachable database from `test_health_when_the_database_is_down` and `raise_server_exceptions=False`: `failed` is 1 |
| `test_counts_payments_by_outcome` | `payments_charge_duration_seconds_count` is 1 for `succeeded` and 1 for `failed` |
| `test_rejects_an_invalid_amount` (existing, both files) | Also: both counts stay 0 |

Run: `uv run --directory demo pytest tests/test_metrics.py`. Expected: FAIL, module not found.

- [ ] **Step 3: Implement `metrics.py`.** A `Histogram` with the label `outcome` and the default buckets, which separate the normal milliseconds from the 2-second timeout. Creating both label children in `__init__` makes them start at 0.

- [ ] **Step 4: Use it.** Each `create_app` creates its own `RequestDurations`, calls `app.add_route("/metrics", durations.endpoint())`, and runs the whole body of `place_order` or `pay` inside `with durations.measure():`. Names and outcomes are the spec's. Logs and answers do not change.

- [ ] **Step 5: Verify.** Run `make check`. Expected: all pass.

---

### Task 2: Prometheus rules and Alertmanager

**Files:** Create the three files in `monitoring/prometheus/` and `monitoring/alertmanager.yml`. Modify `compose.yaml`, `Makefile`.

**Produces:** services `prometheus` and `alertmanager`, the network `monitoring`, and the Make target `check-monitoring`. Prometheus's job names are the service names; `ServiceDown` uses them as `service`.

- [ ] **Step 1: Add the two services to `compose.yaml`**

- Rename `x-demo-logging` to `x-log-limit` with its anchor `&log-limit`, because it is no longer only for the demo. Add `x-monitoring-service: &monitoring-service` with `*hardening`, `*log-limit`, `restart: unless-stopped` and `networks: [monitoring]`.
- `prometheus`: networks `default` and `monitoring`, `./monitoring/prometheus` mounted at `/etc/prometheus`, volume `prometheus_data:/prometheus`, healthcheck `promtool check healthy`. Command: `--config.file=/etc/prometheus/prometheus.yml`, `--storage.tsdb.path=/prometheus`, `--storage.tsdb.retention.time=7d`.
- `alertmanager`: volume `alertmanager_data:/alertmanager`, healthcheck `wget` on `http://127.0.0.1:9093/-/healthy`. Command: `--config.file=/etc/alertmanager/alertmanager.yml`, `--storage.path=/alertmanager`, `--cluster.listen-address=` (empty: there is no cluster).

- [ ] **Step 2: Write `prometheus.yml` and `alertmanager.yml`**

Prometheus: 5-second scrape and evaluation intervals, `rule_files: [alerts.yml]`, Alertmanager at `alertmanager:9093`, and one job per service: `checkout:8000`, `payments:8000`, `loki:3100`, `alloy:12345`, `alertmanager:9093`.

Alertmanager: one route to the receiver `none`, which has no integrations. A comment says that task 7 replaces it.

- [ ] **Step 3: Write the failing rule tests** in `alerts_test.yml`, with 5-second intervals and 10 orders per interval, as the demo sends

| Case | Expected |
|---|---|
| No failures for 5 minutes | No `OrdersFailing` |
| 4% of orders fail for 5 minutes (use 100 orders per interval) | No `OrdersFailing` |
| All orders fail for 10 seconds | No `OrdersFailing`, checked every 5 seconds for the next 90 |
| All orders fail for 2 minutes, then none | Fires within 65 seconds, with the summary `100% of orders are failing.`; gone 60 seconds after recovery |
| No orders at all | No `OrdersFailing` |
| `up{job="loki"}` goes from 1 to 0 | `ServiceDown` silent after 30 seconds, firing after 70, with `service: loki` |

- [ ] **Step 4: Add `check-monitoring` to the `Makefile`** and to `check`. It uses the images from `compose.yaml`:

```make
$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps --entrypoint promtool prometheus check config /etc/prometheus/prometheus.yml
$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps --entrypoint promtool prometheus test rules /etc/prometheus/alerts_test.yml
$(COMPOSE_WITHOUT_SECRETS) run --rm --no-deps --entrypoint amtool alertmanager check-config /etc/alertmanager/alertmanager.yml
```

Create `alerts.yml` with `groups: []`. Run `make check-monitoring`. Expected: the rule tests FAIL because nothing fires.

- [ ] **Step 5: Write the rules**

```yaml
- alert: OrdersFailing
  expr: |
    sum(rate(checkout_order_duration_seconds_count{outcome="failed"}[30s]))
      / sum(rate(checkout_order_duration_seconds_count[30s])) > 0.05
  # Longer than the 30 seconds measured, so that a short burst does not fire it.
  for: 45s
  labels: {severity: critical, service: checkout}
  annotations:
    summary: "{{ $value | humanizePercentage }} of orders are failing."
- alert: ServiceDown
  expr: up == 0
  for: 1m
  labels: {severity: critical, service: "{{ $labels.job }}"}
  annotations:
    summary: "Prometheus cannot read {{ $labels.job }}."
```

Run: `make check-monitoring`. Expected: SUCCESS.

---

### Task 3: Log collection

**Files:** Create `monitoring/loki.yml`, `monitoring/config.alloy`. Modify `compose.yaml`, `Makefile`.

**Consumes:** `*monitoring-service` and the network `monitoring` from Task 2.
**Produces:** services `docker-proxy`, `loki` and `alloy`; the container label `incident-investigator.collect-logs: "true"`; logs in Loki with the label `service`.

- [ ] **Step 1: Write `loki.yml`.** No authentication, one process, in-memory ring, `path_prefix: /loki`, files under `/loki`. Schema `v13` with `tsdb` and a 24-hour index. Retention needs all three: `compactor.retention_enabled: true`, `compactor.delete_request_store: filesystem` and `limits_config.retention_period: 168h`. Usage reporting off.

- [ ] **Step 2: Write `config.alloy`.** `discovery.docker` at `tcp://docker-proxy:2375`, refreshed every 5 seconds and filtered by the label above; `discovery.relabel` copies `__meta_docker_container_label_com_docker_compose_service` to `service`; `loki.source.docker` forwards to `loki.write` at `http://loki:3100/loki/api/v1/push`. Do not parse the lines.

- [ ] **Step 3: Add the services**

- Label `checkout` and `payments` only.
- `docker-proxy`: network `docker-api` only, which is `internal: true`. User `0:0`, `read_only: true`, the socket mounted read-only, healthcheck `./healthcheck`. A comment says why it runs as root. Command:

```yaml
- -listenip=0.0.0.0
- -allowfrom=alloy
- -allowhealthcheck
- -allowHEAD=/_ping
- -allowGET=/v1\..{1,2}/(containers/json|containers/[a-f0-9]+/(json|logs)|networks)
```

- `loki`: `dockerfile_inline` from the pinned image, copying `/bin/busybox` from the pinned BusyBox image to `/usr/bin/wget`. Volume `loki_data:/loki`, healthcheck `wget` on `/ready`.
- `alloy`: user `alloy`, networks `monitoring` and `docker-api`, volume `alloy_data:/var/lib/alloy/data`. Command: `run /etc/alloy/config.alloy --storage.path=/var/lib/alloy/data --disable-reporting --server.http.listen-addr=0.0.0.0:12345`. Waits for a healthy proxy and Loki. Its healthcheck asks `/-/ready` through bash's `/dev/tcp`.

- [ ] **Step 4: Validate.** Add to `check-monitoring`: Loki with `-config.file=... -verify-config`, and `alloy validate /etc/alloy/config.alloy`. Run `make check-monitoring`. Expected: exit 0. Then break one key in each file, see it fail, and undo that.

---

### Task 4: Grafana, password and start

**Files:** Create `monitoring/grafana-datasources.yml`. Modify `compose.yaml`, `Makefile`, `.env.example`, `.env`.

- [ ] **Step 1: Write the data sources.** Prometheus, Loki and Alertmanager (`implementation: prometheus`), each with a fixed `uid` equal to its lowercase name.

- [ ] **Step 2: Add `grafana`.** Port `127.0.0.1:3000:3000`, volume `grafana_data:/var/lib/grafana`, healthcheck `wget` on `/api/health`. `GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:?add it to .env, see .env.example}`. Turn off plugin downloads (`GF_PLUGINS_PREINSTALL_DISABLED`), reporting and update checks (`GF_ANALYTICS_*`).

- [ ] **Step 3: Update the `Makefile` and `.env.example`.** `up` also starts the six services; the `.env` recipe writes the third password; `.env.example` gets `GRAFANA_ADMIN_PASSWORD=replace-me` with one line of explanation.

- [ ] **Step 4: Start it.** Run `make up` before touching `.env`. Expected: it stops and names `GRAFANA_ADMIN_PASSWORD`. Append a random value without printing it, and run `make up` again. Expected: every service healthy.

- [ ] **Step 5: Test Review Focus 5.** Move `.env` aside and run `make down`. Expected: exit 0. Restore `.env` and run `make up`.

---

### Task 5: Documents and acceptance

- [ ] **Step 1: Update the documents** listed in the spec. In `CLAUDE.md`, also add the gotcha about changed configuration files.

- [ ] **Step 2: Run the acceptance list** and note each result for the PR. Item 1's fresh clone waits for Task 6. Ask Prometheus, Loki and Alertmanager from inside their containers.

| Items | How |
|---|---|
| 3 | After 5 minutes of traffic, `amtool alert query` prints no alert |
| 4, 5 | `make break-provider`, then ask Alertmanager every 5 seconds and note when `OrdersFailing` appears. Search Loki for `{service="payments"} \|= "provider did not respond"`. Divide the rate of `checkout_order_duration_seconds_sum{outcome="failed"}` by that of `_count` |
| 10 | In the browser while the alert is active: login, metrics and logs in Explore, and the alert. This is the first use of the Alertmanager data source |
| 6 | `make restore-provider` and note when the alert leaves Prometheus |
| 7 | Stop `checkout`, note when `ServiceDown` appears, start it; repeat with `loki` |
| 8 | The values of Loki's label `service` are exactly `checkout` and `payments` |
| 9 | From Alloy's `bash`, `POST /v1.44/containers/create` through `/dev/tcp/docker-proxy/2375` answers 405. From `provider`, a Python connection to `loki:3100`, `alertmanager:9093` and `docker-proxy:2375` fails |
| Review Focus 3 | In `payments`, write a line of plain text to `/proc/1/fd/1`, then find it in Loki |
| Review Focus 4 | Count one past minute of payments' lines in Loki, restart `alloy`, wait 15 seconds: the count is the same and new lines arrive |
| 11 | Compare a query over a past minute before and after `make down && make up`, for metrics and logs |

- [ ] **Step 3: Final check.** Run `make check && git add -AN && uv run pre-commit run --all-files`. Expected: all pass.

- [ ] **Step 4: Report that the work is ready, with the acceptance results, and wait for the user's approval.** Do not commit before it.

---

### Task 6: Pull request (after approval)

- [ ] **Step 1: Commit**, each with the attribution line the session gives:

1. `docs: add monitoring spec and plan`
2. `feat: add monitoring` (code, tests, configuration, documents, task 3 ticked)

- [ ] **Step 2: Check a fresh clone.** Clone the branch into the scratchpad and run `make install && make check`. Expected: passes. Delete the clone.

- [ ] **Step 3: Rebase on `origin/main`, push, and open the PR** with what was added and each acceptance result.

- [ ] **Step 4: Review.** Run `/clean-code:review <pr> --fix`, rerun `make check` and any affected acceptance item, then commit all fixes as one commit and push. No findings means no commit.

- [ ] **Step 5: Report the PR link and stop.** Do not merge until told to.
