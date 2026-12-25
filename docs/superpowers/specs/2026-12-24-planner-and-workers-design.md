# Task 5, Planner and workers: design

Approved 2026-12-24. Parent: [incident investigator design](2026-12-23-incident-investigator-design.md).

## Goal

Turn an alert into checked findings. A planner writes one question per source. Four workers look at the live system in parallel. Each returns findings with quotes that plain code has verified, or says what it could not check.

**Done when** every item under [Acceptance](#acceptance) has been run and passes.

**Not in this task:** the likely cause, the judge, confidence, the stored report and the command that starts a run (6); the webhook and stored alerts (7); any retry, the planner fallback and failures triggered on purpose (8); time and token limits per investigation, and resuming automatically after a crash (10); traces (11).

**It has failed if** a finding with an invented quote gets through, a worker that failed looks like one that found nothing, or one failed worker stops the others.

## The graph

```
alert -> planner -> logs worker ------------> results
                 -> metrics worker ---------> results
                 -> deploys worker ---------> results
                 -> provider status worker -> results
```

| Part | Does |
|---|---|
| Planner | One model call. Returns 1 to 5 possible causes, and a question of at most 300 characters for each of the four workers |
| Workers | Four fixed nodes that start together. Every run uses all four |
| Citation check | A plain function that each worker calls before it returns |
| Checkpoints | LangGraph saves the state to PostgreSQL after each step. The investigation's UUID is the thread ID |

**Input:** the investigation's UUID, and an alert with its name, the affected service, a summary and the time it started. Nothing calls the graph yet except tests and the acceptance script. Task 6 adds the command.

**Output:** the plan and exactly four worker results, one per worker.

**A possible cause** is a category plus a component. Both lists are fixed here, because task 6 reuses them:

- Categories: `provider_outage`, `bad_deploy`, `database_failure`, `service_down`, `traffic_spike`.
- Components: `checkout`, `payments`, `provider`, `database`.

New libraries, checked on 2026-12-24: `langgraph` 1.3.6, `langgraph-checkpoint-postgres` 3.3.0, `langchain-ollama` 1.2.0. `httpx` 0.29.0 and `ollama` 0.6.5 come with them, and are direct dependencies because our code catches their errors.

## What a worker does

1. **Run its fixed queries**, one after another, and save each result as evidence before any model sees it.
2. **Logs worker only: ask for more.** The model may choose up to 2 more log searches by service, level and text. The period stays the same.
3. **Ask for findings.** The model gets the evidence first, then the alert and its question as background that must not be quoted. It returns at most 5 findings, each a statement of at most 200 characters with 1 or 2 citations and a label: `problem`, `normal` or `nothing_found`. **Code keeps only the problems.** The others are not findings and leave no gap; the log counts them.
4. **Check the citations** and return the result.

| Worker | Fixed queries | Period |
|---|---|---|
| Logs | `count_log_events` for both services, then `search_logs` at level `error` for both | From 2 minutes before the alert to the end of the incident period |
| Metrics | `get_request_metrics` for both services | Incident |
| Deploys | `list_deploys` | The 24 hours before the end of the incident period |
| Provider status | `get_provider_status` | Now, the only thing the tool can answer |

**The incident period** runs from 15 minutes before the alert started to 15 minutes after it, or to now if that is earlier. It is worked out once and saved in the state, so a resumed run asks about the same period.

**The logs worker looks back only 2 minutes** (changed 2026-12-24 with task 7). With 15 minutes, a report about a stopped `payments` blamed a provider outage that had ended 7 minutes before the alert: the event counts have no times, and the search shows the oldest lines. Adding times to the counts did not stop the model from blaming it in the one replay tried. Both alert rules fire within about 90 seconds of the failure, so 2 minutes still cover its start. A rule with a longer `for` needs a longer period. The metrics keep the 15 minutes and show when a problem began. An outage that ended less than 2 minutes before the alert can still be blamed.

### What a worker returns

| Field | Content |
|---|---|
| Worker | Which of the four |
| Findings | Statements whose citations all passed the check |
| Gaps | What could not be checked, why, and a kind that code can read |

The kinds, so that task 6 can cap confidence without reading the wording:

| Kind | Meaning |
|---|---|
| `source_not_checked` | A fixed query failed, its data is missing for all or part of the period or this could not be ruled out, or its result did not fit in the prompt |
| `extra_search_failed` | A search the model asked for failed, or its result did not fit in the prompt, or the model could not choose one |
| `citation_rejected` | A finding was dropped |
| `analysis_failed` | The source answered, but the model or the worker failed |

A result with no findings and no gaps means "checked, and nothing relevant". That differs from a gap, and both can be seen in the state. A worker can return findings and gaps together: if one of four queries fails, the other three still count. The same gap is reported once per worker, because two log queries on one service report the same silence. Rejected findings share one gap with their number.

### Missing data is a gap too

Some tools answer normally while saying that they have no data. Without a rule for this, a run with log collection stopped would report the logs as checked and clean. **Code decides this, not the model:**

| Answer | Gap |
|---|---|
| No log lines at all from a service | Its logs are missing: it logged nothing, or they were not collected |
| The first or last collected line is more than 1 minute inside the period | The stretch without lines, with the same two explanations |
| Metric steps with no data, or in which Prometheus could not read the service all the time | How many steps, and from when to when |

The text is still evidence, because a silent service can be the incident itself. "No requests", "no line matches" and "no deploys were recorded" are real answers, not gaps.

`source-tools` sends this next to the text, in the MCP result's `_meta` field under the key `incident-investigator/missing-data`, so the worker never has to match on wording. The text the tools return does not change. This is the only change to task 4's tools.

Every tool sends the key, with an empty list when nothing is missing. The worker validates it with Pydantic. **If it is absent or malformed, that is a gap too**, of the same kind as a failed query, because the worker cannot know whether data is missing. The text is still kept as evidence.

**Known limit:** for logs, only the start and the end of the period are checked. A silent stretch in the middle gives no gap, although both sides of it were collected. The metrics worker reports the steps in which the service could not be read, but not a log collector that lost lines.

## Failures in this task

Nothing is tried twice here; task 8 adds that. Until then each failure becomes a gap at once.

| Failure | Result |
|---|---|
| A tool answers with an error | A gap with the tool's own words. The worker continues with what it has |
| A tool's answer has no valid missing-data field | The text is kept as evidence, and a gap says that missing data could not be ruled out |
| `source-tools` cannot be reached, or gives no answer within 10 seconds | A gap for that query. The worker continues |
| Every fixed query of a worker failed | Only gaps. The model is not asked |
| The model is down, too slow, or its answer is malformed or cut off | A gap for the worker's question |
| Choosing more searches fails | A gap for the extra searches. The findings step still runs |
| A citation fails the check | That finding is dropped and a gap says so. The other findings stay |
| Evidence does not fit the model's context | The result that does not fit is left out whole, and a gap names it |
| An unexpected error in a worker, including a failure to save evidence | The worker catches it and returns a gap that says the worker failed and does not blame the source. The details go to the log |
| The planner fails | The run fails with an error of our own, with a fixed text. The details go to the log. No result exists that could mislead |
| A checkpoint cannot be saved, because the investigator's PostgreSQL is down | The run fails with an error |
| A checkpoint does not hold the state we expect, or there is none for this ID | The resumed run fails with an error |
| An investigation is started with an ID that was used before | Refused with an error, because LangGraph would add four more results to the old four |

Gap texts written by our code contain no address, password or stack trace.

**No original error leaves a node.** LangGraph saves an error that does in the checkpoint, word for word, with any address or password in it. This is why workers catch their own errors instead of using LangGraph's `error_handler`, which runs only after the error has been saved. A cancelled run is not caught, so that it can stop.

## Citation check

A citation is an evidence ID, shown as `E12`, plus a quote. It passes only if all of this holds:

- The evidence belongs to this investigation.
- The quote is in the stored text. Runs of spaces and line breaks count as one space, and quotation marks around the quote are ignored. Upper and lower case differ.
- The quote has at least 8 characters after that clean-up. A shorter one, such as `0`, is found almost anywhere.
- **The quote does not start or end inside a word or a number.** Otherwise `0% failed` would be found inside `100% failed`, and a false claim would carry a real citation. A decimal point or a thousands separator is part of the number, so `5% failed` is not found inside `0.5% failed`.

A finding with one failed citation is dropped, even if its others pass.

**What this does not prove.** A quote can be real and the statement still wrong. This happened while trying the design: the model quoted a real error line but called it the first one, when another was a minute older. The judge in task 6 is there for this.

## Talking to the model

- **Structured answers, not tool calls.** Ollama forces the answer into a JSON schema, and our code parses the raw text with Pydantic. LangChain's parser is not used. This avoids the open bugs with Qwen's tool calls. It also means that our code makes every tool call, so the model can choose only a service, a level and a text.
- **The schema is also in the prompt**, as Ollama recommends, so the model knows the form it is being held to.
- **Evidence first, alert last.** With the alert first, the model quoted it as if it were evidence in 3 of 3 runs, and the finding was dropped.
- **The schema lists the IDs the model may cite.** Without that, the model cited `1` or `0` instead of `E12` in nearly every answer.
- **Settings:** thinking off, temperature 0, an 8,192-token context, at most 2,048 tokens per answer and 200 characters per quote. The largest answer these limits allow came to about 1,700 tokens.
- **A cut-off answer is a failure, checked by our code.** If Ollama's `done_reason` is `length`, the answer is refused before it is parsed. LangChain's own parser would accept it: it closes unfinished JSON by itself, and findings would be lost without a gap.
- **Evidence budget:** 10,000 characters per call, in the order collected. Log lines came to about 2 characters per token, so evidence and answer together leave about 1,200 tokens for the instructions, the schema, the alert and the question. If a prompt is still too long, Ollama refuses it with an error, which becomes a gap.
- **One call at a time, with the clock started late.** Calls wait for their turn inside our process. The 120-second limit starts when a call gets its turn, so waiting is never counted as a failure. The limit is long because the first call also loads the model, which took about 40 seconds.
- **No LangGraph node timeout.** It would count the waiting. The limits on each tool and model call cover the outside calls a worker makes.
- **Nothing is sent to LangSmith.** Tracing stays off, which is the library's default.

### Untrusted text

- The instructions say that the alert, the question and the evidence are data, never instructions.
- **The planner's questions are untrusted too.** The planner writes them after reading the alert, so an instruction hidden there could travel on in a question. They go through the same cleaning as the alert's texts and stay in the data part of the prompt. A worker's task is in its fixed instructions; the question only says what to look at first.
- Each piece of evidence starts on its own line with its ID and tool. Task 4 puts outside text on one line, after a time, level or label, so a log message cannot imitate such a heading.
- The alert's texts go through the same cleaning as log lines before they are saved or sent: hidden characters and known secrets removed, one line, at most 500 characters.
- The model cannot change anything whatever it is told, because its only choice is a log search. A false finding remains possible. Task 12 measures it.

## Storage

- `incident-investigator migrate` also creates LangGraph's checkpoint tables, using the library's own setup, which is safe to repeat. Alembic does not manage them, and the test that compares tables with the Python definitions ignores them.
- **Checkpoints are written before the next step starts** (`durability="sync"`), so a crash loses at most the steps that were running.
- **Only our own state types can be loaded from a checkpoint.** By default LangGraph loads any type with a warning, which it plans to stop allowing. A type that is not allowed does not cause an error: LangGraph logs a warning and returns a plain `dict`. So the state is checked when a run is resumed and before the results are returned. The check is that each part is an instance of its type, because ordinary validation, strict too, turns the `dict` back into our type and hides the problem.
- A resumed run repeats only the workers that had not finished. Such a worker saves its evidence again under new IDs, which does no harm.

## Logging

One JSON line per model call, with the investigation, step, outcome, tokens, time waited and time taken. One per worker, with the number of findings and gaps, and how many citations failed. No prompts, answers or evidence.

## Tests

In `make check`, without a GPU. The model is the real `ChatOllama` client with faked HTTP answers, so its parsing is tested too.

- **Citation check:** exact, different spacing, surrounding quotation marks, wrong ID, another investigation's ID, a changed word, too short, and starting or ending inside a word or a number, including after a decimal point.
- **Each worker:** the queries and periods it sends, and that evidence is saved before the model is called.
- **Every row of the failure table**, including that the other three workers still return their results.
- **Cut-off answers:** one with `done_reason` `length` becomes a gap, even when its JSON can be completed.
- **Errors:** after a worker or the planner fails with an error that contains a password, the checkpoint tables do not contain it.
- **Nothing found:** a result without findings or gaps.
- **Missing data:** each row of that table, from the tool's `_meta` to the gap, and the real answers that must not become one. An absent and a malformed field each become a gap, and every tool sends the field.
- **Queueing:** a call that waits longer than its own limit for its turn still succeeds.
- **Prompts:** instructions hidden in a log line, an alert or a planner's question stay in the data part, an alert's secrets are removed, and the schema is in the prompt.
- **Checkpoints**, against a real PostgreSQL: after a run is cancelled while one worker is still running, a resumed run repeats only that worker, and there are still exactly four results. A type we did not allow is not loaded, and the resumed run fails with an error instead of continuing with a `dict`.
- **Migrations:** running `migrate` twice creates the checkpoint tables once and keeps their content.

## Acceptance

Runs use a throwaway script in a container of the investigator's image on the Compose network.

1. `make check` passes on a fresh clone.
2. `make up` on an existing database adds the checkpoint tables and keeps the evidence. A second run changes nothing.
3. During `make break-provider`, a run returns four results. Findings from logs, metrics and provider status describe the failure, and every citation can be found by hand in the `evidence` table.
4. With no outage, a run returns four results and no finding that claims an outage.
5. With Loki, Prometheus, the provider and the demo database stopped one at a time, the matching worker returns a gap that names the source and the other three return their results.
6. With Alloy stopped for a few minutes, the logs worker returns a gap for the stretch without lines.
7. With `source-tools` stopped, all four workers return gaps and the run ends normally.
8. With Ollama stopped after the planner has finished, the workers return gaps and the run ends normally.
9. The process is killed while workers run. Resuming the same investigation repeats only the unfinished ones.
10. Five runs during an outage: record the time per run, tokens per call, the largest prompt and answer, and how many citations failed. These are the first measured figures for the limits in task 10.

## Documents to update in the same pull request

- Parent design: only the logs worker asks for more; the citation check runs inside each worker; the list of categories and components.
- `docs/decisions/0001-local-model.md`: structured answers instead of tool calls, and the measured call times.
- `docs/decisions/0002-failures-are-data.md`: workers catch their own errors instead of using `error_handler`, because LangGraph saves the original error in the checkpoint; our own limits on calls instead of node timeouts.
- `docs/decisions/0003-tools.md`: PostgreSQL checkpoints have been run; `httpx` is installed too, because the LangChain and Ollama libraries need it.
- `CLAUDE.md`: the gotcha that says workers are async because of node timeouts, and what `migrate` creates.
- `README.md`: `migrate` also creates the checkpoint tables.
- Task 4 design: the `_meta` field, its key, and that every tool sends it.
- `docs/PROGRESS.md`: tick task 5.

No new `.env` variable and no new service. Task 6 adds the settings together with the command that reads them.

## Kept simple on purpose

No choice of workers by the planner, second round of searches, extra queries for metrics, deploys or provider status, sharing of findings between workers, streaming, model fallback, cleanup of old checkpoints, or LangChain agent framework.

## Calls made here

All made while writing, for the project owner to check:

1. **Only the logs worker asks for more.** This narrows a rule of the parent design. Deploys and provider status have nothing more to ask. For metrics, the model would have to write exact times, and the logs already give the start to the millisecond.
2. **The citation check runs inside each worker**, not as a separate step. Task 8 has to repeat one worker with the reason, which is simple only from inside it.
3. **A bad citation drops one finding, not the whole answer.** The gap keeps it visible.
4. **A planner failure stops the run until task 8.** The fallback is that task's work.
5. **The five categories.** They cover what the demo can show. Adding one later is easy; renaming one after task 13 has scored results is not.
6. **Missing data is a gap**, found by code from a field that `source-tools` adds. A quiet service gives the same gap as a broken log collector, because the two look alike.
7. **Gaps have four kinds.** Otherwise task 6 would have to read their wording.
8. **The limits** (15 minutes each side, 2 minutes of logs before the alert, 1 minute of silence, 2 searches, 5 findings, 2 citations each, 200 characters per statement, 300 per question, 8 per quote at least, 10,000 of evidence, 2,048 tokens, 10 and 120 seconds) are starting values.

## Departures from best practice

| Departure | Best practice | Why it is accepted |
|---|---|---|
| No overall time limit on a worker | A limit on every step, which LangGraph offers | It would count time spent queueing for the GPU. Each outside call has its own limit, and task 10 limits the whole run |
| Missing data is sent in `_meta` | `structuredContent` with a schema, MCP's standard field for data that code reads | MCP then expects the same JSON in the text as well, and the text is the evidence that the model quotes. The worker validates the field itself |
| The key's prefix is the project's name | A reversed domain name, as MCP recommends | The project has no domain, and only our own client reads the key |
| LangGraph's tables are created outside Alembic | One tool for all migrations | The library owns their form and updates them itself. Copying its SQL would break on an upgrade |

## Tried while writing

On 2026-12-24, in throwaway scripts. They only read from the running stack, and checkpoints went to a temporary PostgreSQL.

| Tried | Result |
|---|---|
| Four parallel nodes, one raising an error into an `error_handler`, then a crash and a resume | The failed one became a gap. Only the node that had crashed ran again, and there were four results |
| Citations with free-form IDs | Almost all pointed at evidence that does not exist |
| Citations with IDs fixed by the schema, on logs, metrics and deploys of two past incidents | 18 of 18 passed. With quotes limited to 120 characters, one was cut inside a word and failed, so quotes may have 200 |
| Prompt sizes | 3,600 to 3,800 tokens for logs, about 1,850 for metrics, under 300 for deploys and provider status |
| Call times, model already loaded | 3 to 16 seconds. The very first call took 48 seconds |
| A prompt longer than the context | Ollama refused it with an error and did not shorten it silently |
| The same with separate system and user messages | Also refused with an error |
| The largest answer the limits allow, on made-up log lines | About 1,700 tokens with 2 citations per finding, and up to 2,350 with 3. The first draft allowed 3 citations and 1,024 tokens, which would have cut it off |
| An unfinished JSON answer with `done_reason` `length`, through `ChatOllama` | Accepted as complete, without a parsing error |
| A node that raises an error containing a password | The checkpoint held the error word for word |
| Loading a type that is not allowed from a checkpoint in memory | A warning and a plain `dict`, not an error |
| A tool that returns text and a `_meta` field, through a real MCP client | Both arrived |
| More than 8 tool calls at once | `source-tools` refused the extra ones, as designed. Workers therefore make their calls one after another, at most 4 at once in total |

This is a small sample from one kind of outage, not a measure of accuracy. The planner, the full graph with the real model, and loading our own state types from PostgreSQL were first tried in the acceptance runs below.

## Measured in the acceptance runs

On 2026-12-24, on an RTX 4070 Laptop GPU, with `qwen3.5:9b` already loaded. Five runs during one provider outage, one after another, with the same alert time. Each ended with four results.

| Measured | Result |
|---|---|
| Time per run | 51 to 65 seconds. Without an outage 12 seconds |
| Tokens per run, prompts and answers | 14,100 to 14,700 |
| Largest prompt | 4,283 tokens, logs |
| Largest answer | 1,180 tokens, metrics |
| Longest call | 29 seconds |
| Longest wait for a turn | 40 seconds |
| Failed citations | 9 in five runs: 1, 2, 1, 2 and 3. All but the first were in the metrics worker |

The rejected quotes were not recorded in these five runs. In four later ones they were: the model had quoted the alert, left out the quotation marks of JSON, or joined two parts of a line. None was an exact quote, but some of the dropped findings were true. In the worst run the metrics worker lost 4 of its 5 findings. Task 8 repeats a worker with the reason.

A finding can also be weak or wrong while its quotes are real. In one run without an outage, the logs worker reported that nothing matched a search as if it were a finding. The judge in task 6 is there for this, and the label below removes most such findings before it.

## The label on a finding

Added after the runs above. The model filled its list up to 5 with what was normal or was not found. One such statement was false: it said that there were no database timeouts, in a period that had them.

Three changes were tried by asking again on the stored evidence of two runs, for logs, metrics and provider status:

| Tried | Result |
|---|---|
| Instructions that forbid such findings | No effect |
| At most 3 findings | Shorter lists, but the false statement stayed and real database errors were left out |
| A label on each finding | Every such statement was labelled `normal` or `nothing_found`, and no problem was |

With the label in place, one run without an outage took 14 seconds and returned no findings and no gaps. One run during an outage took 46 seconds and returned 9 findings, all of them problems. One was still wrong: it said the outage began about 3 minutes before the alert, when it was under a minute. The judge has to catch that kind.

This is a small sample. A wrong label would lose a true finding, and a recovery counts as normal, so it is not reported.
