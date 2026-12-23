# incident-investigator

Multi-agent incident investigator built with LangGraph: a planner, parallel workers and a judge find the likely cause of an outage, even when a worker fails.

**Status:** only the foundation exists so far: the Python project, its checks, the container image, and a Compose stack with PostgreSQL and a local model. No agent is built yet. See the [design](docs/superpowers/specs/2026-12-23-incident-investigator-design.md) and the [progress list](docs/PROGRESS.md).

## Prerequisites

- Linux with an NVIDIA GPU. The default model needs about 6.5 GB of GPU memory.
- NVIDIA driver and [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- Native Docker Engine with Compose. Docker Desktop cannot give containers the GPU on Linux.
- [uv](https://docs.astral.sh/uv/) 0.14.0 and make
- About 20 GB of free disk

## Start

```bash
make install   # dependencies and git hooks
make check     # lockfile, format, lint, Compose file, types and tests
make up        # start PostgreSQL and Ollama, and check the model runs on the GPU
```

The first `make up` downloads the model (6.6 GB) and writes a random database password to `.env`. Later starts reuse both.

| Command | Does |
|---|---|
| `make format` | Formats and fixes lint findings |
| `make build` | Builds the investigator image |
| `make logs` | Follows the service logs |
| `make down` | Stops the services and keeps their data |

No ports are published. To open the database, run `docker --context default compose exec postgres psql -U investigator`.

## Use another model

Set `OLLAMA_MODEL` in `.env` to any model from the [Ollama library](https://ollama.com/library), then run `make up` again. It must fit fully in GPU memory.

## If the GPU check fails

Ollama falls back to the CPU without an error, so `make up` fails unless the model is fully on the GPU. Check in this order:

1. **CUDA on the host.** `python3 -c "import ctypes; print(ctypes.CDLL('libcuda.so.1').cuInit(0))"` must print `0`. `nvidia-smi` can work while this fails. If it prints anything else, reboot.
2. **The Docker context.** The Makefile uses `default`, the native engine. Check that `DOCKER_CONTEXT` is not set to something else.
3. **GPU memory.** `nvidia-smi` shows what is using it, and `ollama ps` shows models loaded by an Ollama installed on the host.
