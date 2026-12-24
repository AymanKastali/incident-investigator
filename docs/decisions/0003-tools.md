# 3. Choose common tools, and few of them

Date: 2026-12-23. Changed 2026-12-24: Tempo replaces Langfuse, and httpx2 replaces httpx.

**Decision and reasons**

- **LangGraph** for the agents: a project requirement, and widely used.
- **MCP** for the source tools: the standard used by similar projects, with one read-only server as a clear boundary.
- **Tempo** to store agent traces: one container that receives OpenTelemetry directly, viewed in the Grafana we already run. Its local storage is meant for development, which fits a project that runs on a laptop.
- **httpx2** for HTTP calls: the maintained continuation of httpx, by Pydantic. Starlette's test client, which FastAPI uses, now warns when it runs on httpx.
- **PostgreSQL** for data, saved progress and the queue: one investigation runs at a time, so a separate queue is not needed.

**Left out:** Redis, Celery, Kafka, Kubernetes and a vector database (not needed); Langfuse (its LLM views are better than Grafana's, but it adds 7 containers); LangSmith (self-hosting needs an Enterprise plan); LiteLLM (LangChain already switches models); DeepEval (incidents have known answers, so our own code can score them).

**Not yet run:** the MCP server, the monitoring containers and PostgreSQL checkpoints. Stage 1 tests these first. Tempo follows in stage 2.

**Similar projects, to credit in the README:** [HolmesGPT](https://github.com/HolmesGPT/holmesgpt), [OpenSRE](https://github.com/Tracer-Cloud/opensre) and [OpsPilot](https://github.com/seppam/opspilot), which is the closest. This project differs in its parallel workers, separate judge and visible worker failures.
