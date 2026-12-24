# 1. Run a local model through Ollama

Date: 2026-12-23

**Decision.** Use `qwen3.5:9b` on Ollama, with thinking off and an 8,192-token context. Keep the model in configuration, behind LangChain's chat model interface.

**Why.** It is free, needs no API key and fits an 8 GB GPU. In a quick test on an RTX 4070 Laptop GPU it used 6.5 GB, returned valid structured output with exact quotes in 5 of 5 checked calls, and took 3.5 seconds per worker-sized call.

**Consequences**

- Ollama runs in Docker Compose like everything else, so one command starts the project and its version is pinned. This needs the NVIDIA Container Toolkit and the native Docker Engine, both documented prerequisites. The model is downloaded once into a volume.
- Model calls queue: four sent together took 14 seconds. Waiting in the queue must not count as a worker failure.
- The context size must be set explicitly, because [Ollama defaults to 4k](https://github.com/ollama/ollama/blob/main/docs/context-length.mdx) on this hardware.
- The model answers in a JSON schema that Ollama enforces, and never calls a tool itself. Our code makes every tool call. This avoids the bugs below.
- Ollama has [open bugs](https://github.com/ollama/ollama/issues/16383) reading Qwen tool calls, so malformed answers are an expected failure.
- Measured on 2026-12-24 in five runs during an outage: 0.5 to 29 seconds per call, and 51 to 65 seconds per run of planner and workers.
- Its reasoning on real incidents is untested. If measured accuracy is too low, change the model.
