# 3. Choose common tools, and few of them

Date: 2026-12-23. Changed 2026-12-24: Tempo replaces Langfuse, httpx2 replaces httpx, and Alloy and a Docker proxy join the monitoring tools; the MCP server runs as its own service; the webhook's network, lock and token file.

**Decision and reasons**

- **LangGraph** for the agents: a project requirement, and widely used.
- **MCP** for the source tools: the standard used by similar projects, with one read-only server as a clear boundary. It is its own service over HTTP, so the process that talks to the model holds no access to the sources. The cost is one more container.
- **Tempo** to store agent traces: one container that receives OpenTelemetry directly, viewed in the Grafana we already run. Its local storage is meant for development, which fits a project that runs on a laptop.
- **Alloy** to send container logs to Loki: Grafana's current collector. Promtail, the older one, reached end of life in March 2026.
- **wollomatic/socket-proxy** between Alloy and Docker: access to the Docker socket amounts to root on the host, even when it is mounted read-only. The proxy allows only the few reads that Alloy needs.
- **httpx2** for HTTP calls: the maintained continuation of httpx, by Pydantic. Starlette's test client, which FastAPI uses, now warns when it runs on httpx. The original httpx is installed too, because `langchain-ollama` and `ollama` are built on it. Our code makes no request with it and imports it only to catch its errors.
- **PostgreSQL** for data, saved progress and the queue: one investigation runs at a time, so a separate queue is not needed. An advisory lock keeps it to one across processes, because `make investigate` can meet an automatic run. PostgreSQL releases the lock when a process dies.
- **FastAPI** for the webhook, as in the demo.
- **A network of its own, `alerts`,** between Alertmanager and the investigator. On the `monitoring` network, the process that talks to the model could read Loki directly and go around the source tools.
- **The webhook token as a file** in Alertmanager, a Compose secret whose source is the variable in `.env`, because Alertmanager reads no environment variables in its configuration.

**Left out:** Redis, Celery, Kafka, Kubernetes and a vector database (not needed); Langfuse (its LLM views are better than Grafana's, but it adds 7 containers); LangSmith (self-hosting needs an Enterprise plan); LiteLLM (LangChain already switches models); `langchain-mcp-adapters` (version 0.3.2 requires `mcp` below 2, and saving each result as evidence needs our own step around a call anyway); DeepEval (incidents have known answers, so our own code can score them).

**Departures from best practice in the monitoring**

- Passwords are environment variables, not secret files. The whole project does this; a task in [PROGRESS.md](../PROGRESS.md) moves them all.
- The Docker proxy runs as root, because the group that owns the socket differs between machines. It has no capabilities.
- Loki keeps its data on one local disk. Losing 7 days of demo logs does no harm.
- Nothing outside watches Prometheus. Its healthcheck shows a failure but sends nothing.

**Not yet run:** Tempo, which follows in stage 2. PostgreSQL checkpoints, the monitoring containers and the MCP server run since 2026-12-24.

**Similar projects, to credit in the README:** [HolmesGPT](https://github.com/HolmesGPT/holmesgpt), [OpenSRE](https://github.com/Tracer-Cloud/opensre) and [OpsPilot](https://github.com/seppam/opspilot), which is the closest. This project differs in its parallel workers, separate judge and visible worker failures.
