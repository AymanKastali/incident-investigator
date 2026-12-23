# 3. Choose common tools, and few of them

Date: 2026-12-23

**Decision and reasons**

- **LangGraph** for the agents: a project requirement, and widely used.
- **MCP** for the source tools: the standard used by similar projects, with one read-only server as a clear boundary.
- **Langfuse** to view agent traces: popular and self-hosted. It adds 7 containers, so it is optional.
- **PostgreSQL** for data, saved progress and the queue: one investigation runs at a time, so a separate queue is not needed.

**Left out:** Redis, Celery, Kafka, Kubernetes and a vector database (not needed); LangSmith (self-hosting needs an Enterprise plan); LiteLLM (LangChain already switches models); DeepEval (incidents have known answers, so our own code can score them).

**Not yet run:** the MCP server, the monitoring containers and PostgreSQL checkpoints. Stage 1 tests these first. Langfuse follows in stage 2.

**Similar projects, to credit in the README:** [HolmesGPT](https://github.com/HolmesGPT/holmesgpt), [OpenSRE](https://github.com/Tracer-Cloud/opensre) and [OpsPilot](https://github.com/seppam/opspilot), which is the closest. This project differs in its parallel workers, separate judge and visible worker failures.
