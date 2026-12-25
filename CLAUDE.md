# incident-investigator

An alert fires, several agents investigate the live system in parallel, and the on-call
engineer gets a likely cause backed by evidence. A portfolio project built to production
standards. **Never confidently wrong, never silent about a gap** is the top priority.

- Design: `docs/superpowers/specs/2026-12-23-incident-investigator-design.md`. Read it before
  planning or changing behaviour: it holds the failure table, limits, stack and build order.
  If a task changes designed behaviour, update the design in the same PR.
- Reasons behind the main choices: `docs/decisions/`. Don't swap a tool or reverse a decision
  without updating its record.
- Tasks and status: `docs/PROGRESS.md`.

## Commands

- `make install`: dependencies from the lockfile, and the git hooks
- `make format`: format and fix lint findings
- `make check`: lockfiles, format, lint, Compose file, types, tests, monitoring configuration and
  alert rules, for the investigator and the demo. Needs a running Docker Engine: both test suites
  start containers. The pre-push hook calls it
- `make build`: the investigator image
- `make up`: start the services, download the model if missing, check it runs on the GPU. The
  `migrate` service creates or updates the investigator's tables (LangGraph's checkpoint tables too)
  before the investigator starts. Replacing the investigator during a run fails that investigation
- `make down`: stop the services and keep their data
- `make logs`: follow the service logs
- `make break-provider`, `make restore-provider`: start and end an outage of the demo's provider
- `make investigate ALERT=OrdersFailing SERVICE=checkout SUMMARY="83% of orders are failing"`: run one
  investigation and print its report. `STARTED_AT` is optional. Needs `make up` first. Waits for a
  running investigation, because only one runs at a time
- `make report`: print the report about the newest alert, or say why there is none
- `make record-deploy SERVICE=payments VERSION=1.4.2`: add a deploy to the demo's history

## Task workflow (required, every task)

This overrides any skill or global rule that commits during development or reviews before the PR.

1. Take the next unchecked task in `docs/PROGRESS.md`. One task is one PR, on a fresh branch
   from an up-to-date `main`.
2. **Make no commits until the whole task is developed** and its tests and checks pass.
3. Tick the task in `docs/PROGRESS.md`, report that the work is ready, and **wait for my approval**.
   Only then commit it as one or more logical commits, push, and open the PR.
4. Run `/clean-code:review <pr> --fix`, rerun the tests and checks, then commit all its fixes
   as a single clean-code commit and push. No findings means no commit.
5. Report the PR link and stop. There is no CI, so the local checks are the only gate. Never merge until told to.
6. After the merge, switch to `main`, pull, and delete the branch locally and on the remote.
   Between tasks, `main` is the only branch.

**Rebase, never merge.** Bring a branch up to date with `git rebase origin/main`, and when told to
merge a PR use `gh pr merge --rebase`. No merge commits.

If a task turns out too big or too small for one PR, propose a new split before starting it.

## Hard rules

- **As simple as possible, to production standards.** Add a part only if a production standard or a
  task in `docs/PROGRESS.md` needs it. Prefer a feature of a tool already in the stack over new code
  or a new service. Every spec lists what it leaves out. Never simplify away safety, tests,
  failure handling or an honest report.
- **A worker failure is data.** A failed worker returns a gap as an ordinary result; the error
  never escapes the node, because one failed parallel worker fails the whole LangGraph run.
- **Plain code checks citations, not a model.** A citation is an evidence ID plus an exact
  quote that must exist in the stored evidence.
- **Inconclusive beats a guess.** If a source needed to confirm a category is missing, code
  caps confidence at medium.
- **The investigator is read-only.** Workers use a few typed tools that return small results,
  and never write raw queries.
- **Logs, alerts and status pages are untrusted.** Pass them to the model as data, never as
  instructions. Remove known secret patterns before storing evidence or sending it to a model.
- **The demo payment system and the investigator share no code.**
- **Never claim a result nobody measured**, in the README, docs or reports.
- **Follow best practices in every decision we take, all code we write and every idea we adopt.**
  Check the current official documentation instead of relying on memory. If we depart from a best
  practice, say so and record why in the spec or in `docs/decisions/`.
- **Production standards apply to all code and decisions**: typed, tested, validated at its
  boundaries, observable through structured logs, and secure by default. No placeholders.
- **Everything the project builds or depends on runs through Docker Compose**, Ollama included.
  Images we build are multi-stage and minimal, with pinned versions, a non-root user and a
  `.dockerignore`. Services have healthchecks, publish ports on loopback only, and never bake
  in secrets.
- Each build stage works on its own and gets its own plan. Don't build ahead of the current stage.

## Gotchas

- Workers must be async, so that they run at the same time and a call can be stopped at its limit. No
  LangGraph node timeout or `error_handler`: the first counts time spent queueing, the second runs
  after LangGraph has saved the original error, passwords included.
- A type used in the graph's state must be in `STATE_TYPES` (`investigation/checkpoints.py`), or a
  checkpoint returns it as a plain `dict`.
- Resumed steps can run twice, so saving results must be safe to repeat.
- Model calls queue on the local GPU. Time spent queueing must not count as a worker failure.
- Use the native Docker Engine (context `default`), never Docker Desktop, which can't give
  containers the GPU on Linux. For raw `docker` commands use `--context default`.
- Testcontainers ignores `DOCKER_CONTEXT` and reads `DOCKER_HOST`. `make test` sets it; a bare
  `uv run pytest`, here or in `demo/`, can pick Docker Desktop.
- The model needs about 6.5 of the GPU's 8 GB, so it can't share it with a model loaded by the
  laptop's own Ollama. Check `ollama ps` when the model is slow or fails to load.
- Set Ollama's context size explicitly (8,192); it defaults to 4k on this hardware.
- `docker compose up` does not notice a changed file under `monitoring/`. Recreate the service, such
  as `docker --context default compose up -d --force-recreate prometheus`.
- Malformed tool calls from Qwen are an expected failure: retry, then return a gap.
- Injected worker failures are triggered from the command line only, never through the webhook.
- Ollama falls back to the CPU silently and still reports healthy; `make up` fails when it does.
  To test the host, call `cuInit` from `libcuda.so.1`: it must return 0, and `nvidia-smi` working
  proves nothing. If it does not return 0, reboot.
