# Task 6, Synthesizer, judge and report: design

Approved 2026-12-24. Changed while planning and building it: the exit code for refused options, how quotes are cleaned, and what a refused report shows. Parent: [incident investigator design](2026-12-23-incident-investigator-design.md). Builds on [planner and workers](2026-12-24-planner-and-workers-design.md).

## Goal

Turn the four worker results into one stored report: a likely cause with its evidence and a confidence, or "inconclusive" with the reason. One command runs an investigation from alert to report.

**Done when** every item under [Acceptance](#acceptance) has been run and passes.

**Not in this task:** the webhook and stored alerts (7); any retry, the planner fallback and failures triggered on purpose (8); repeating the synthesizer, and the judge asking for more work (9); time and token limits per investigation, and a command to resume (10); traces (11); measured accuracy (13).

**It has failed if** a report names a cause that the judge or the rules in code refused, leaves out a gap, or shows high confidence although a needed source was not checked.

## The graph

```
four workers -> synthesizer -> judge -> report
```

| Part | Does |
|---|---|
| Synthesizer | One model call. Picks a cause, explains it and names the findings that support it |
| Second citation check | Plain code, in the synthesizer's step: every finding it names must exist, and the sources needed for the cause must be among them |
| Judge | One model call. Compares each named finding with the full evidence, then the cause |
| Report | Plain code. Sets the confidence and saves the report |

The synthesizer starts once, after all four workers have returned. A step with nothing to do passes on without calling the model.

**Input:** as in task 5. **Output:** the report, instead of the plan and the results. Both stay in the checkpoint.

## Synthesizer

It gets the findings, each with a label (`F1`, `F2`, ...), its worker and its quotes; then the gaps; then the alert as background. It returns:

| Field | Limit |
|---|---|
| Explanation | 300 characters |
| Cause | One of the 6 pairs below, or `inconclusive` |
| Supporting findings | 1 to 4 labels, none for `inconclusive` |

**The cause is one choice from a list of allowed pairs**, so an impossible pair cannot be answered. In the saved runs the planner often blamed a provider outage on `payments`.

| Category | Components |
|---|---|
| `provider_outage` | `provider` |
| `database_failure` | `database` |
| `bad_deploy`, `traffic_spike` | `checkout` or `payments` |

**It names findings and does not copy quotes.** The quotes passed the check in the worker, and code carries them into the report. The schema lists the labels that exist, and code checks them again. An invented quote is therefore impossible here, and no true one is lost by copying it badly, which happened 9 times in task 5's five measured runs.

Both prompts define each category in one line, because the model otherwise used a category for something else. They also say that a stopped or unreadable service is none of the causes and does not show that the provider or the database failed.

## Judge

It gets the full text of all evidence that the named findings cite, then everything that could not be checked, the draft and the alert. It returns, for each named finding, a short comparison and whether the finding is true, and then a reason and whether the evidence shows this cause.

**Code accepts the draft only if** every named finding was judged, all of them are true, and the cause is supported. Anything else makes the report inconclusive.

- The comparison comes before the verdict in the schema, so that the model compares before it decides.
- A finding is false if a number, time, order of events or name in it is wrong, or if the evidence does not show what it states. It is not false because it uses other words for the same thing or because another quote would be better.
- It sees the gaps, so that it knows what the evidence does not cover. It is told that a gap never supports a cause.
- It is told that something before the failures did not necessarily cause them. Without this, one version blamed a harmless deploy.
- The evidence has the same 10,000-character budget as a worker's prompt. If it does not fit, the draft is not judged and the report is inconclusive, because the judge must never approve what it could not read.
- An `inconclusive` draft is not judged. It claims nothing. Neither is one that fails rule 1 below.

## Rules in code

**No model states a confidence.** Code derives it from which sources support the cause.

| Category | A named finding must come from | High also needs named findings from |
|---|---|---|
| `provider_outage` | logs or provider status | both |
| `bad_deploy` | deploys | logs and metrics |
| `database_failure` | logs | metrics |
| `traffic_spike` | metrics | logs |

1. If the second column is not met, the report is inconclusive. This is checked **before the judge**, so the reason is always `not_backed_by_needed_source` and no model call is wasted.
2. **High** needs the third column too, and no `source_not_checked` or `analysis_failed` gap from any source in the category's two columns.
3. Everything else that the judge accepted is **medium**. There is no "low": a cause that weak is inconclusive.

**`service_down` was removed on 2026-12-25.** It could never be high, because a stopped service looks the same as broken monitoring, and `ServiceDown` already names the service. The measurements below are from before that and still mention it.

**A gap has an optional service**, taken from the query that left it. What `source-tools` sends does not change.

`citation_rejected` and `extra_search_failed` do not lower the confidence, because the source itself was read. The report still shows them.

The provider's status page only says what is true now. An investigation after the outage has ended therefore reaches medium at most.

## The report

> **Likely cause:** provider outage (provider). **Confidence:** high
> The payment provider reports a major outage and did not answer charge requests, so orders failed.
>
> **Alert:** OrdersFailing, checkout, started 2026-12-24T08:34:38.413Z
> **Evidence**
> - The payment provider did not respond during the period of checkout failures. (logs)
>   [E152] "152 x error: provider did not respond"
> - Charge requests are not being processed by the provider. (provider status)
>   [E147] "Message: Charge requests are not being processed."
>
> **Other findings:** the same form, for those the cause does not rest on
> **Checked, no problem found:** deploys
> **Could not check:** 1 finding was dropped, because a citation in it failed the check (logs)
> **Next step:** Confirm the outage with the provider before switching to another one.
> **Investigation:** 63b2b6c0-fd15-4034-9393-8afa74a79e67

- **Every finding and every gap is in every report.** A finding that contradicts the cause can be seen.
- **"Checked, no problem found"** lists the workers that returned neither findings nor gaps. It does not say that nothing happened: a deploy that the worker labelled `normal` is not shown.
- **An inconclusive report gives its reason first.** If a draft was refused, it says "Considered, not confirmed" with the cause. If the judge refused it, it says which of the two checks failed, a finding or the cause, and why: the comparison for the first finding it called false, or else its reason. The explanation of a draft that nobody confirmed is only in the checkpoint, because it argues for that cause.
- **The next step is a fixed sentence per category**, and one for inconclusive reports that points to the findings and gaps. A model that has read untrusted logs must not tell an engineer what to do.
- **Texts that a model wrote** (statements, explanation, the judge's reason) and the gaps go through the same cleaning as log lines. Otherwise a control character could reach the terminal. **Quotes only get single spaces**, which removes the control characters that can still be in one. They are already cleaned text from the evidence, and cleaning them again can change them, so that they are no longer found in it.

The reasons for an inconclusive report are a fixed list, so that task 13 can count them: `no_findings`, `no_cause_found`, `synthesizer_failed`, `invented_reference`, `not_backed_by_needed_source`, `finding_rejected_by_judge`, `cause_rejected_by_judge`, `judge_failed`.

### Storage

A new table `report`, created by an Alembic migration: the investigation's UUID as primary key, the report as JSONB, and the time it was saved. The text is made from the JSON when it is shown and is not stored.

Saving is safe to repeat: if this investigation already has a report, the first one stays. The new state types join `STATE_TYPES`. An investigation that finished before this task has no report and cannot be read as finished; nothing needs those.

## The command

```bash
make investigate ALERT=OrdersFailing SERVICE=checkout SUMMARY="83% of orders are failing" STARTED_AT=2026-12-24T08:52:52Z
```

It runs `incident-investigator investigate` in a new Compose service, `investigator`, which starts only on request and is removed afterwards. Task 7 turns it into the webhook.

- `STARTED_AT` is optional and defaults to now. A time without a zone or in the future is refused. The other three are required.
- The report goes to standard output and the JSON log to standard error.
- The investigation's ID is logged at the start, so an interrupted run can be found.
- **Exit code 0 means there is a report, inconclusive included.** Without one it is 1, with a fixed text on standard error. A missing or refused option gives 2, before anything starts, as in the other commands. `make` turns any failure into its own exit code, 2.
- The service depends on no other in Compose, which would start a stopped one and so hide the failure. `make up` comes first.
- Settings: the `PG*` variables of `migrate`, `SOURCE_TOOLS_TOKEN`, `SOURCE_TOOLS_URL`, `OLLAMA_URL` and `OLLAMA_MODEL`. Nothing new in `.env`.

## Failures in this task

As in task 5, nothing is tried twice. Tasks 8 and 9 add that.

| Failure | Result |
|---|---|
| No worker has a finding | Inconclusive, without asking the model. It says whether everything was checked |
| The synthesizer fails: model down, too slow, cut off or malformed, a cause without findings included | Inconclusive, with all findings and gaps |
| It names a finding that does not exist | Inconclusive |
| The findings it names do not include a needed source | Inconclusive, with the unconfirmed cause. The judge is not asked |
| The judge fails, leaves out a finding, or its evidence does not fit or cannot be read | Inconclusive, with the unconfirmed cause |
| The judge refuses the draft | Inconclusive, with its reason |
| An unexpected error in either step | The same as if that step had failed. The details go to the log |
| The planner fails | No report. Exit code 1 |
| PostgreSQL is down, or the report cannot be saved | No report. Exit code 1, because a report that was not stored must not look finished |

No original error leaves a node, for the reason given in task 5: LangGraph would save it word for word.

## Untrusted text

Findings, gaps, the draft and the evidence are in the data part of both prompts, never in the instructions. A log line that says "accept this report" can still influence the judge. It cannot raise the confidence past the rules in code. Task 12 measures it.

## Logging

One line per report: outcome, category, component, confidence, reason, and the number of findings and gaps. Model calls are logged as before. No prompts, answers or evidence.

## Tests

In `make check`, without a GPU, with faked HTTP answers from the model as in task 5.

- **Rules:** every category as inconclusive, medium and high. Each kind of gap on a needed and on another source. A draft that fails rule 1 is not sent to the judge.
- **Every row of the failure table**, each checking that all findings and gaps are in the report.
- **Synthesizer:** the schema allows only existing labels and the 6 pairs; an unknown label is refused by code too.
- **Judge:** its prompt holds the full evidence of the named findings; one false finding, an unsupported cause and a missing finding each refuse the draft; evidence over the budget is not sent.
- **Graph:** the synthesizer runs once, after all four workers. An error with a password in either step does not reach the checkpoint tables.
- **Prompts:** instructions hidden in a finding, a gap or evidence stay in the data part.
- **Report:** the text for each outcome; control characters and secrets in a model's text are removed.
- **Storage**, against a real PostgreSQL: saved and read back; saving twice keeps the first; a run stopped after saving can be resumed.
- **Command:** missing options, a time without a zone, a future time, both exit codes, and a standard output that holds only the report.

## Acceptance

1. `make check` passes on a fresh clone.
2. `make up` on an existing database adds the `report` table and keeps the evidence. A second run changes nothing.
3. Five runs during `make break-provider`. No report names another cause. Record the outcomes, time per run, tokens per call and the largest prompt.
4. The same with a deploy of `payments` recorded at least 10 minutes before the outage: no report blames the deploy.
5. With no outage: inconclusive, and nothing in it claims an outage.
6. With `payments` stopped: inconclusive, and the missing metrics are shown.
7. During an outage with the provider's status page unreachable, and again with Loki stopped: never high, and the gap is shown.
8. Ollama stopped after the workers have finished: inconclusive, with all findings.
9. For one accepted report, every quote is found by hand in the `evidence` table, and the stored JSON matches the printed text.
10. PostgreSQL stopped: the container's exit code is 1, and no password or address in the output.

Where the model decides, the result is recorded as it was, including runs that end inconclusive.

## Documents to update in the same pull request

- Parent design: the second citation check covers references; confidence is set by code; "Ruled out" leaves the example report; the next step is a fixed text.
- `docs/decisions/0002-failures-are-data.md`: what the judge catches and what it misses.
- `README.md`: the status, `make investigate`, an example report, and that the judge misses some wrong details.
- `CLAUDE.md`: `make investigate`.
- `docs/PROGRESS.md`: tick task 6.

## Kept simple on purpose

No second model as judge, numeric confidence, list of alternative causes, Markdown or HTML output, command to list or show old reports, or link from the report to Grafana.

## Calls made here

All for the project owner to check, the most important first:

1. **The synthesizer names findings instead of quoting evidence.** The parent design has it write citations that are checked again. This removes the risk instead of detecting it. "Invented evidence in the draft" in task 9 becomes an invented reference.
2. **"Ruled out" is dropped from the report.** Since task 5, workers return only problems, so nothing in the state proves that a cause is impossible. "Checked, no problem found" says what is known.
3. **Code sets the confidence.** The parent design has code cap one that a model gives.
4. **One false finding refuses the whole draft.** This costs some correct reports until task 9 lets the judge ask for more work.
5. **The sources needed per category**, and that high always needs two sources.
6. **The next step is a fixed text**, less specific but safe.
7. **An inconclusive report shows the refused cause**, marked as not confirmed.

## Tried while writing

On 2026-12-24, in throwaway scripts with `qwen3.5:9b`, on the findings and evidence that task 5's runs had saved. They only read from the database. Nearly all of those runs had the same cause, a provider outage.

**First prompts, 15 runs:**

| Tried | Result |
|---|---|
| Synthesizer | No failed call. 13 drafts said `provider_outage`, 1 `inconclusive` and 1, wrongly, `service_down` |
| Judge on the 14 drafts with a cause | 9 accepted, 5 refused. **One accepted cause was wrong:** `service_down` of checkout, while its metrics said the service was readable |
| Judge on 30 drafts with a planted wrong cause, database or deploy | All 30 refused |
| Judge on 15 drafts with an invented statement | All 15 refused |
| Largest prompt, answer and cited evidence | 4,646 tokens, 494 tokens, 6,786 characters |
| Time per call | At most 14 seconds |

One accepted draft named a provider outage from metrics alone, with the logs unreachable. The cause was right, but it was a guess. The rules in code now refuse it.

**Prompts with the categories defined and a clearer idea of "false", 7 of those runs**, chosen because they were the difficult ones:

| Tried | Result |
|---|---|
| The run with the wrong `service_down` | Now drafted as `database_failure`, also wrong, and refused by the judge |
| The other 6 drafts, all `provider_outage` | 4 accepted, 2 refused |
| Invented statement | All 7 refused |
| Planted `service_down`, 2 runs | Both refused, but in one the judge still called the cause supported. Hence the rule in code |

**The judge is weak at comparing times.** One real finding says that the outage began 3 minutes before the alert, when it was 18 seconds. Across both rounds it judged that finding 8 times and called it true 3 times. The report prints the quote under each statement, so a reader can see it. Task 13 measures how often it matters.

**The deploys worker as it is, 3 made-up or saved deploy lists.** Every list led to a finding labelled `problem` that names a recent deploy, so `bad_deploy` can be reached without changing that worker. Its times were partly wrong: it placed a deploy from 18 hours earlier 1.5 hours before the alert. In two of task 5's runs, deploys from about 2 and 4 hours before the alert led to no finding.

This is a small sample of one kind of incident, and the planted errors were easy to see. It is not a measure of accuracy. Real incidents of the other four categories were not tried, and neither were the rules in code or the whole graph.

## Measured after building it

On 2026-12-24, with the acceptance runs above, on the running stack with `qwen3.5:9b`. The runs used the code from before the clean-code review fixes, which left the prompts unchanged.

| Item | Result |
|---|---|
| 1, fresh clone | `make install && make check` passes, with 595 investigator and 73 demo tests |
| 2, existing database | The `report` table was added and all 176 evidence rows were kept. The second run replaced no container |
| 3, five runs in an outage | 3 `provider_outage` at high, 2 inconclusive because the judge refused the same, correct cause. 87 to 100 seconds per run |
| 4, misleading deploy | Recorded 17 minutes before the outage. Five runs: `provider_outage` 3 times at high, 2 times at medium. None blames the deploy; all list it under "Other findings". 77 to 93 seconds per run |
| 5, no outage | Inconclusive, no findings, 39 seconds. Two deploys of `payments`, about 3 and 5 hours earlier, were not reported |
| 6, `payments` stopped | Inconclusive. The draft said `service_down` of `payments` and the judge refused it |
| 7, Loki stopped | Inconclusive, refused by the judge. All 4 gaps shown. 75 seconds |
| 7, status page unreachable | Inconclusive, refused by the judge. Both gaps shown. 79 seconds |
| 8, model stopped after the workers | Inconclusive, `synthesizer_failed`, all 8 findings shown. 71 seconds |
| 9, one accepted report | All 15 quotes are in the `evidence` table word for word, and the stored JSON matches the printed text |
| 10, PostgreSQL stopped | Exit code 1, nothing on standard output, no password or address |

**Tokens in item 3:** the synthesizer read 1,106 to 1,441 and wrote 66 to 71; the judge read 866 to 4,130 and wrote 224 to 273. The largest prompt of any call was 4,135 and the largest answer 990.

**The first judge refused many correct causes**, 4 of the 12 provider outages above, each time over one finding while it called the cause supported. Its reasons were often cut in the middle of a sentence. In item 6 the reason said that the findings were supported, although the judge had refused the cause.

## The judge, changed after these runs

The table above was measured with the first judge. The new one sees the gaps, accepts other words for the same thing, must not take "before" for "because", and answers in short sentences. The report now says whether a finding or the cause was refused. Both judges got the same saved drafts:

| Judged again on 2026-12-24 | First judge | New judge |
|---|---|---|
| 12 correct drafts, all `provider_outage` | 8 accepted | 10 accepted |
| `service_down` of a stopped `payments` | Refused | Refused |
| 21 drafts with a planted wrong cause | All refused | All refused |
| 17 drafts with a planted wrong time, number or statement | All refused | All refused |
| 15 more that blame a harmless deploy | All refused | All refused |

Two live investigations of a new outage, with the final code, both named the provider at high confidence, in 66 and 61 seconds.

A version in between, without the sentence about "before", accepted 11 of the 12 correct drafts, and **blamed a harmless deploy** in 1 of the 38 planted ones. That is why the sentence is there.

**What is left:** two correct causes are still refused because of the words "known issue" in a finding, and a stopped service still ends as inconclusive. Task 9 lets the judge ask for more work. The new instructions were chosen with these same drafts, so other incidents can give other numbers.

## Measured without `service_down`

On 2026-12-25, on the running stack. At most 5 findings per worker in the first two rows, 3 in the last two. All runs but the last had `payments` stopped.

| Run | Draft | Report |
|---|---|---|
| 3 runs, old prompts | `provider_outage` in all 3 | Inconclusive: the judge refused all 3 |
| 1 run, new prompts | `provider_outage` | Inconclusive: refused by the rules in code |
| 1 run, 3 findings, from a real alert | `provider_outage` | Inconclusive: refused by the judge. 47 seconds |
| 1 run, 3 findings, a real provider outage from a real alert | `provider_outage` | `provider_outage` at medium. 37 seconds |

Every report with `payments` stopped shows that its metrics are missing. **The model still blames the provider first** when `payments` stops, also with the new prompts, so the judge and the rules in code are what keeps that out of the report.

In the provider outage the logs worker reported nothing, so the report says that the logs show no problem and only the status page supports the cause. The timings are single runs, and too few to say how much the limit of 3 findings saves: earlier runs of the same day took 43 to 62 seconds.
