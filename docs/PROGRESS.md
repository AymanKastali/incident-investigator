# Progress

One line = one task = one PR, in build order. Details live in the
[design](superpowers/specs/2026-12-23-incident-investigator-design.md) and [decisions](decisions/).

## Stage 1: one incident, end to end

- [x] 1. Foundation: uv project, Ruff, ty, pytest, git hooks, production Dockerfile, Compose with PostgreSQL and Ollama on the GPU, model downloaded once into a volume
- [x] 2. Demo payment system: checkout and payments services, database, fake provider with a status page, traffic generator, deploy history, a command that breaks the provider
- [x] 3. Monitoring: Prometheus, Loki, Grafana and Alertmanager in Compose; a provider outage fires a real alert
- [x] 4. Evidence and source tools: evidence storage with IDs and migrations, secret removal, read-only MCP server for logs, metrics, deploys and provider status
- [x] 5. Planner and workers: LangGraph graph with PostgreSQL checkpoints, parallel async workers returning findings or gaps, citation check
- [ ] 6. Synthesizer, judge and report: draft, second citation check, verdict, confidence cap, stored report, command-line run
- [ ] 7. Webhook: token check, stored alert, background run one at a time, related alerts grouped by Alertmanager; the outage produces a report with no manual step

## Stage 2: failure handling

Every row of the design's failure table gets a test.

- [ ] 8. Source and worker failures: retries, gaps, malformed answers, invented evidence, planner fallback, failures triggered from the command line
- [ ] 9. Report failures: invented evidence in the draft, judge rounds, synthesizer, judge or model down
- [ ] 10. Limits and recovery: time and token limits, resume after a crash, results safe to save twice
- [ ] 11. Agent tracing: OpenTelemetry traces of each step and model call with its duration and tokens, stored in Tempo and viewed in the existing Grafana

## Stage 3: measurement

- [ ] 12. Recorded incidents: a set with known answers, including misleading ones and one with instructions to the model hidden in a log line, that can be run again
- [ ] 13. Scoring: accuracy and how often it is confidently wrong, with and without the judge and recovery

## Stage 4: presentation

- [ ] 14. README: one-command setup, architecture, measured results, known limits, credits, a full example report and a recording of a failed run recovering, for readers without a GPU
- [ ] 15. Optional: GitHub Actions running the checks and the image build. Decide at the end; the project is not deployed
- [ ] 16. Secret files: every password moves from an environment variable to a Compose secret, so that reading a container's settings through the Docker API does not show it
