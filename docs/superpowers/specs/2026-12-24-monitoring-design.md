# Task 3, Monitoring: design

Approved 2026-12-24. Parent: [incident investigator design](2026-12-23-incident-investigator-design.md).

## Goal

Watch the demo payment system the way a real team would. When the provider goes down, a real alert fires from real measurements, and the metrics and logs needed to investigate it can be queried.

**Done when** every item under [Acceptance](#acceptance) has been run and passes.

**Not in this task:** the tools that query Prometheus and Loki (4); sending alerts to the investigator, and grouping them (7); agent traces and Tempo (11).

**It has failed if** the alert is triggered by anything but measured order failures, the alert or the collected logs give away the provider's state, or monitoring stops working without anyone noticing.

## Services

```
checkout, payments --metrics--> prometheus --alerts--> alertmanager
checkout, payments --logs--> docker-proxy --> alloy --> loki
                          grafana reads prometheus, loki and alertmanager
```

| Service | Does |
|---|---|
| `prometheus` | Reads the metrics of checkout, payments, Loki, Alloy and Alertmanager every 5 seconds and evaluates the alert rules as often |
| `alertmanager` | Holds the active alerts. Its only receiver sends nothing until task 7 |
| `loki` | Stores the logs, as a single process with files on a volume |
| `alloy` | Reads the container logs and sends them to Loki |
| `docker-proxy` | Gives Alloy a small, read-only part of the Docker API |
| `grafana` | Lets a person look at all of it, with the three data sources already set up |

### Networks

| Network | Members |
|---|---|
| `default`, the existing one | The demo, the investigator's services and Prometheus |
| `monitoring` | Prometheus, Alertmanager, Loki, Alloy and Grafana |
| `docker-api`, with no way out | Alloy and the proxy |

Loki and Alertmanager accept data without a login. On their own network, the demo cannot reach them, so the provider cannot send false logs or alerts. Prometheus joins both networks because it reads checkout and payments. The demo can therefore query it, but not change it: the options that accept data or commands over HTTP stay off, as they are by default.

Configuration lives in a new root folder, `monitoring/`, mounted read-only.

Versions checked on 2026-12-24, to be pinned by digest: Prometheus 3.17.0, Alertmanager 0.35.1, Loki 3.7.11, Alloy 1.23.0, Grafana 13.4.1, [wollomatic/socket-proxy](https://github.com/wollomatic/socket-proxy) 1.14.0. The demo gets one new library, `prometheus-client` 0.27.0.

## Metrics

Checkout and payments each serve `GET /metrics` on their existing port, with one histogram that gives both the count and the duration:

| Metric | Label `outcome` |
|---|---|
| `checkout_order_duration_seconds` | `paid`, `failed` |
| `payments_charge_duration_seconds` | `succeeded`, `failed` |

- **Every valid request is counted once, whatever goes wrong.** An unexpected error, such as the database being down, counts as `failed`. Requests refused with a 422 are not counted.
- Both outcomes exist from the start with a count of 0, as [Prometheus recommends](https://prometheus.io/docs/practices/instrumentation/). Otherwise the first failures would be missed.
- Each app has its own metrics registry, so tests do not affect each other.
- No order IDs or error reasons in labels. Reasons are in the logs.

**The provider is a third party, so Prometheus does not read it.** Traffic plays the customers, so it is not monitored either.

## Alerts

| Alert | Fires when | For |
|---|---|---|
| `OrdersFailing` | More than 5% of the orders of the last 30 seconds failed | 45 seconds |
| `ServiceDown` | Prometheus cannot read checkout, payments, Loki, Alloy or Alertmanager | 1 minute |

- `OrdersFailing` describes what customers notice, not a cause. Its text gives the measured percentage and never mentions the provider.
- `OrdersFailing` waits longer than the period it measures. Otherwise a few seconds of failures would stay in the measurement long enough to fire it.
- `ServiceDown` is there because a stopped checkout reports no failures, so `OrdersFailing` would stay silent. It also covers the monitoring services, because logs that stop arriving must not go unnoticed.
- `ServiceDown` cannot report everything. If Alertmanager is down, the alert shows only in Prometheus and Grafana. If the proxy is down, Alloy still answers, so only the proxy's healthcheck shows it. If Prometheus is down, nothing fires.
- A provider outage fires only `OrdersFailing`: every service stays up.
- Each alert has the labels `severity` and `service`, and a summary. `service` is `checkout` for `OrdersFailing`, where it is measured, and the stopped service for `ServiceDown`.

## Logs

- Alloy collects only containers that carry a label set in `compose.yaml`: checkout and payments. The provider's logs are never collected, as task 2 requires, and a new service is left out until someone adds the label.
- Each line is stored unchanged, with one label of ours: `service`, from the Compose service name. A crash message that is not JSON is therefore kept too. Loki detects the level itself, so errors are found with `{service="payments"} | detected_level="error"`.
- Alloy remembers its position on a volume, so restarting it neither loses nor repeats much.

**Access to Docker.** Access to the Docker socket amounts to root on the host, and mounting it read-only does not change that. So only the proxy gets the socket. It allows listing containers and networks, and inspecting and reading the logs of a container; it refuses everything else. Only Alloy can reach it.

What remains: inspecting a container shows its environment, passwords included, for every container on the machine. Alloy could read those, but its configuration never collects them. The investigator gets no access to the proxy.

## Running it

- `make up` starts monitoring with everything else.
- **Grafana is the only published port**, at `127.0.0.1:3000`. Its password is `GRAFANA_ADMIN_PASSWORD`: generated with the others when `.env` is missing, and added by hand once to an existing `.env`. Compose stops and names it if it is missing. Grafana applies it only when its volume is first created. So, as with the databases, `make up` refuses to generate a new `.env` while that volume exists.
- Metrics and logs are kept for 7 days. Prometheus, Alertmanager, Loki, Alloy and Grafana each have a volume, so `make down` keeps their data.
- The services use the existing hardening, log size limit and restart policy. Alloy's image runs as root by default, so it is set to its own `alloy` user. The proxy runs as root without any capabilities, because the socket's group differs between machines.
- Usage reporting, update checks and Grafana's plugin downloads are turned off, so nothing calls out while running.
- Every service has a healthcheck. Loki's image has no shell and no health command, so a two-line build adds BusyBox's `wget` to it.

## Tests

In `make check`:

- **Metrics:** success, failure and an unexpected error each count once under the right outcome; a refused request does not count; both outcomes are present before the first request.
- **Alert rules**, with `promtool test rules`: silent when healthy, below the threshold, on a 10-second burst and with no orders; `OrdersFailing` fires during an outage and clears after it; `ServiceDown` fires when a service stops.
- **Configuration:** the validators of Prometheus, Alertmanager, Loki and Alloy, run from the images in `compose.yaml`, so versions are written once.

The whole chain is checked by hand through the acceptance list. An automated version would need the full stack for several minutes on every push.

## Acceptance

1. `make check` passes on a fresh clone.
2. `make up` ends with every service healthy. With an `.env` from task 2 it stops and names the missing password.
3. With no outage, 5 minutes of traffic fires no alert.
4. Within 90 seconds of `make break-provider`, Alertmanager holds `OrdersFailing` and no other alert.
5. During the outage, Loki returns `provider did not respond` for payments, and Prometheus shows orders failing after about 2 seconds each.
6. Within 2 minutes of `make restore-provider`, the alert is gone from Prometheus.
7. Stopping checkout fires `ServiceDown` within 90 seconds, and so does stopping Loki.
8. Loki holds logs of checkout and payments only.
9. Through the proxy, creating a container is refused. From the provider's container, Loki, Alertmanager and the proxy cannot be reached.
10. Grafana shows metrics, logs and the active alert, and asks for a login. It is the only published port, on loopback.
11. Metrics and logs from before `make down` are still there after `make up`.

## Documents to update in the same pull request

- `README.md`: monitoring, how to open Grafana, the new password line for an existing `.env`, the published port and the disk space needed.
- `CLAUDE.md`: what `make check` now covers.
- Parent design: Alloy and the proxy in the stack table.
- `docs/decisions/0003-tools.md`: why Alloy and the proxy, that the monitoring containers have now been run, and the departures below.
- `.env.example`: `GRAFANA_ADMIN_PASSWORD`.
- `docs/PROGRESS.md`: tick task 3, and add a task that moves every password to a secret file.

## Departures from best practice

| Departure | Best practice | Why it is accepted |
|---|---|---|
| Passwords are environment variables | Secret files, which would also hide them from Alloy | The whole project does this, so changing it is a separate task |
| The proxy runs as root | A non-root user | The socket's group differs between machines. It has no capabilities, and access to the socket already amounts to root |
| Loki keeps its data on one local disk | Replicated or object storage | The project runs on one laptop, and losing 7 days of demo logs does no harm |
| Nothing outside watches Prometheus | A second, independent monitor | It would need another system. The healthcheck shows the failure, but sends nothing |

## Kept simple on purpose

No dashboards, container or host metrics, database metrics, recording rules, notifications to people, or login and TLS between the services.

## Calls made here

All made while writing, for the project owner to check:

1. **Alloy collects the logs.** Promtail, the older tool, [reached end of life in March 2026](https://grafana.com/docs/loki/latest/send-data/promtail/).
2. **A proxy in front of the Docker socket**, at the cost of one more small container.
3. **No dashboard.** Grafana's Explore and alert pages are enough to look around, and the parent design rules out a custom dashboard. One could help the README in task 14.
4. **Two alerts, not one.** `ServiceDown` goes beyond the task's wording, to avoid a silent gap. Task 7 decides whether one about a monitoring service starts an investigation.
5. **5%, 30 seconds and 45 seconds** are starting values. The demo has no failures when healthy, so 5% leaves room without hiding an outage.
6. **Grouping waits for task 7**, the first to receive alerts.
7. **Log lines can be lost** if Loki stays down longer than Alloy keeps retrying.

Tried in throwaway containers before building: logs reaching Loki through Alloy and the proxy, the proxy refusing to create a container, the separate networks, reading the metrics of the monitoring services, every healthcheck, both alert rules against simulated measurements, and Grafana reaching Prometheus and Loki with plugin downloads off. **Not tried:** the alerts against the real demo, and Grafana's Alertmanager data source.
