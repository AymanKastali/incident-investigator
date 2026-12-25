# Synthesizer, Judge and Report Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or superpowers:subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. **This repo overrides both skills: no commits before Task 8, and no review before the PR is open.** Load the `clean-code` skill before writing production code.

> **Changed on 2026-12-25, after this plan was carried out:** the category `service_down` was removed. The steps below still show it. The [design](../specs/2026-12-24-synthesizer-judge-report-design.md) says what applies now.

**Goal:** `make investigate` turns an alert into one stored report: a likely cause with evidence and a confidence that code sets, or "inconclusive" with the reason.

**Architecture:** Three nodes follow the four workers in the LangGraph graph: synthesizer, judge, reporter. The first two each make at most one model call and write one `Conclusion` to the state. Plain code decides whether the sources back the cause, sets the confidence, and builds, saves and prints the report.

**Tech Stack:** LangGraph, langchain-ollama, Pydantic, SQLAlchemy, Alembic, Typer, structlog, Testcontainers. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-24-synthesizer-judge-report-design.md`

## Global Constraints

- Limits on the model's answers: explanation 300 characters, 1 to 4 supporting findings, comparison 120, judge's reason 200. Evidence for the judge: 10,000 characters in all, the workers' budget.
- Nothing is tried twice. No retry, judge round, time or token limit, webhook, resume command or trace: later tasks add them.
- No model states a confidence. There is no "low".
- Every finding and every gap is in every report.
- No original error leaves a node: raise our own error `from None`. Catch `Exception`, never `BaseException`.
- Findings, gaps, draft, evidence and alert go into the user message, never into the instructions.
- Never log a prompt, an answer or evidence. The new command prints the report to standard output and its log to standard error; `source-tools` keeps logging to standard output.
- No new variable in `.env`. Never delete a data volume. Never print `.env`.
- The text and the missing data that `source-tools` sends do not change.

**Running checks:** as in the task 5 plan. For a bare `uv run pytest`, first `export DOCKER_HOST=$(docker context inspect default --format '{{.Endpoints.docker.Host}}')`. The full gate is `make -j4 --output-sync=target check`.

**Learned from a trial while planning** (Python 3.14, warnings as errors):

- `graph.add_edge([worker, ...], "synthesizer")` runs the synthesizer once, with all results.
- `JsonPlusSerializer` rebuilds a model with a union field (`LikelyCause | Inconclusive`) and a `UUID` field correctly. The union also survives `model_dump(mode="json")` and back.
- A `str` field turns a `Service` member into a plain `str`, so `Service` need not join `STATE_TYPES`.
- `clean_outside_text` makes `Authorization: [secret removed]` longer each time. The other secret forms tried stay the same.
- `str.split` treats some control characters as spaces (`\x0b`, `\x1c`, `\x85`), so a quote that passed the citation check can still contain them.
- `make` passes command-line variables to the shell's environment. `"$$SUMMARY"` keeps quotation marks and backticks intact, where `"$(SUMMARY)"` would run them.

## Changes to the spec

Found while planning. Task 7 writes them into the spec.

| Spec says | Plan does | Why |
|---|---|---|
| Without a report the exit code is 1 | A missing or refused option gives 2, before anything starts | Typer's convention, already tested for `source-tools` |
| Quotes go through the same cleaning as log lines | Quotes only get single spaces. Statements, explanation, judge's text and gaps get the full cleaning | A valid quote is already cleaned text from the evidence. Cleaning it again can change it, and then it is no longer found in the evidence |
| A refused report shows the judge's reason | If a finding was called false, it shows the comparison for the first such finding. Otherwise the reason | The reason is about the cause and can sound like approval while a finding is false |
| Nothing about the explanation of a draft that is not confirmed | It is in the checkpoint only, not in the report | It argues for a cause that nobody confirmed |

## Review Focus

1. `ALERT` is forgotten in `make investigate`, so an empty text arrives: refused with exit code 2, and no investigation starts. (Task 6)
2. Cleaning makes a 200-character statement longer than 200: the report is still built, saved and read back. (Task 5)
3. The judge calls a finding false but writes an approving reason: the report shows why the finding is false. (Task 4)
4. The synthesizer names the same finding twice: it counts and is shown once. (Task 3)
5. A statement contains a NUL character, which PostgreSQL's JSONB refuses: it is removed and the report is saved. (Task 5)

## Files

In `src/incident_investigator/investigation/`:

| File | Responsibility |
|---|---|
| `confidence.py`, new | Which sources each cause needs, and the confidence they allow |
| `synthesizer.py`, new | The synthesizer's step, with the check of its references |
| `judge.py`, new | The judge's step |
| `report.py`, new | Building a report from the state |
| `report_text.py`, new | The printed form of a report |
| `report_storage.py`, new | The `report` table: saving and reading |
| `state.py` | Also the conclusion and the report |
| `prompts.py` | Also the causes, findings, gaps and draft as text for a model |
| `citations.py` | Also finding the evidence that a citation names |
| `evidence_collection.py` | Gaps carry the service |
| `checkpoints.py`, `investigator.py` | New state types; the three new nodes |

Elsewhere: `cli.py`, `json_logging.py`, `migrations/env.py`, `migrations/versions/0002_create_report.py` (new), `compose.yaml`, `Makefile` and the documents. Each new module gets `tests/test_<module>.py`.

---

### Task 1: What a conclusion and a report are

**Files:** Modify `state.py`, `evidence_collection.py`, `checkpoints.py`, `tests/test_state.py`, `tests/test_evidence_collection.py`, `tests/test_workers.py`, `tests/test_checkpoints.py`.

**Produces**, in `state.py`, all models `_Frozen`:

```python
class Gap:                          # changed
    kind: GapKind; text: str; service: str | None = None

class InconclusiveReason(StrEnum):  # no_findings, no_cause_found, synthesizer_failed, invented_reference,
                                    # not_backed_by_needed_source, rejected_by_judge, judge_failed
class Confidence(StrEnum):          # medium, high

class Draft:
    cause: PossibleCause; explanation: str; supporting_findings: list[str]   # labels, such as F1

class Conclusion:
    """Accepted if it has a draft and no reason against it."""
    draft: Draft | None = None
    inconclusive_reason: InconclusiveReason | None = None
    judge_reason: str | None = None

class SourcedFinding:   worker: Worker; finding: Finding

# No length limits below, because cleaning can make a text longer.
class ReportedFinding:  worker: Worker; statement: str; citations: list[Citation]
class ReportedGap:      worker: Worker; kind: GapKind; service: str | None; text: str
class LikelyCause:
    cause: PossibleCause; confidence: Confidence; explanation: str; supporting_findings: list[ReportedFinding]
class Inconclusive:
    reason: InconclusiveReason; unconfirmed_cause: PossibleCause | None = None; judge_reason: str | None = None
class Report:
    investigation_id: UUID; alert: Alert; outcome: LikelyCause | Inconclusive
    other_findings: list[ReportedFinding]; gaps: list[ReportedGap]; workers_without_problems: list[Worker]

def label_findings(results: Sequence[WorkerResult]) -> dict[str, SourcedFinding]
```

`Citation.quote` keeps its limit of 200, because single spaces never make a quote longer. `InvestigationState` gains `conclusion: NotRequired[InstanceOf[Conclusion]]` and `report: NotRequired[InstanceOf[Report]]`. `InvestigationResult` and `to_result` stay until Task 5.

- [ ] **Step 1: Write the failing tests.**

| Test | Assertion |
|---|---|
| `test_findings_are_labelled_in_the_order_of_the_workers` | Results given as provider status, logs (2 findings): `F1` and `F2` are the logs', `F3` the status page's. The order of `Worker` counts, not that of the list |
| `test_without_findings_there_are_no_labels` | `{}` |
| `test_a_gap_names_the_service_of_its_query` | `EvidenceCollection`: a failed tool, a result that is too long, unknown missing data and a sentence of missing data each give `service="payments"` for `SEARCH`, and `None` for `STATUS` |
| `test_every_state_type_is_allowed`, extended | The state also holds a `Conclusion` with a draft and a `Report`, once with each outcome. After loading, `type(report.outcome)`, the enums in it and `gaps[0].kind` have our types |

Existing expected gaps of `checkout` or `payments` get their `service`.

- [ ] **Step 2: Run them.** `uv run pytest tests/test_state.py tests/test_evidence_collection.py tests/test_workers.py tests/test_checkpoints.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** `Query` gets a property `service -> str | None`, used by `__str__` too. `add_gap(kind, text, service=None)`: the gaps that a query leaves pass its service, those about the model or a citation do not. Add every new model and enum that a state can hold to `STATE_TYPES`; `SourcedFinding` is never saved.
- [ ] **Step 4: Run them again**, with Ruff and ty. Expected: pass.

---

### Task 2: Rules for the confidence

**Files:** Create `confidence.py`, `tests/test_confidence.py`.

**Produces:**

```python
def is_backed(cause: PossibleCause, sources: Set[Worker], results: Sequence[WorkerResult]) -> bool
def confidence_in(cause: PossibleCause, sources: Set[Worker], results: Sequence[WorkerResult]) -> Confidence
```

`sources` are the workers whose findings the draft names. `confidence_in` is only called for a cause that is backed.

| Category | Backed by at least one of | High also needs all of |
|---|---|---|
| `provider_outage` | logs, provider status | logs, provider status |
| `bad_deploy` | deploys | logs, metrics |
| `database_failure` | logs | metrics |
| `traffic_spike` | metrics | logs |
| `service_down` | metrics | never high |

- [ ] **Step 1: Write the failing tests.** Parametrized over the table.

| Test | Assertion |
|---|---|
| `test_a_cause_without_its_needed_source_is_not_backed`, each category | With every source outside its second column: `False`. No sources at all: `False` |
| `test_one_needed_source_backs_a_cause` | Each source of the second column alone: `True`, and `medium` |
| `test_all_sources_give_high`, the four categories that can be high | `high` without gaps |
| `test_a_gap_in_a_counted_source_prevents_high`, for `source_not_checked` and `analysis_failed` in each source of either column | `medium` |
| `test_a_gap_that_does_not_count_keeps_high` | `citation_rejected` or `extra_search_failed` in a counted source, and `source_not_checked` in a source outside both columns: `high` |
| `test_service_down_needs_missing_metrics_of_that_service`, for `payments` | No gap: `False`. A metrics gap for `checkout`: `False`. For `payments`: `True`. A logs gap for `payments`: `False`. An `analysis_failed` metrics gap: `False` |
| `test_service_down_is_never_high` | All four sources: `medium` |

- [ ] **Step 2: Run** `uv run pytest tests/test_confidence.py`. Expected: import error.
- [ ] **Step 3: Implement** the table as one constant that both functions read.
- [ ] **Step 4: Run again**, with Ruff and ty. Expected: pass.

---

### Task 3: Synthesizer

**Files:** Create `synthesizer.py`, `tests/test_synthesizer.py`. Modify `prompts.py`, `tests/test_prompts.py`, `tests/conftest.py`.

**Consumes:** `label_findings`, `Conclusion`, `Draft`, `is_backed`.

**Produces:**

```python
# prompts.py
CAUSE_DEFINITIONS: str
def describe_cause(cause: PossibleCause) -> str                              # "provider_outage of provider"
def describe_findings(findings: Mapping[str, SourcedFinding]) -> str

# synthesizer.py
async def draw_conclusion(model: LanguageModel, alert: Alert, results: Sequence[WorkerResult]) -> Conclusion
```

`FakeOllama.answer_each_step` gets `draft=` and `verdict=`, chosen by the property names `cause` and `cause_supported` in the schema. Both default to an answer that leads to an inconclusive report.

The prompts below are the measured ones. Do not reword them.

`CAUSE_DEFINITIONS`:

```text
Causes: provider_outage: the outside payment provider does not answer or reports an outage.
bad_deploy: a deploy listed in the deploy history broke the service. database_failure: the database
refuses or loses connections or queries. service_down: the service itself stopped, so that
monitoring could not read it; a running service whose requests fail is not down. traffic_spike: far
more requests than before.
```

Synthesizer, followed by `CAUSE_DEFINITIONS` and `UNTRUSTED_DATA_RULE`:

```text
You write the conclusion of an incident investigation in a shop. checkout takes orders and stores
them in a database. payments charges them through an outside provider. From the findings, choose the
one cause that explains the alert, or inconclusive if the findings do not show a cause. A symptom,
such as failed orders, is not a cause. The part that is broken is the cause, not the part that shows
the symptom. Explain it in at most two short sentences that use only what the findings say. Then
list the 1 to 4 findings that support the cause best, from different sources if possible. For
inconclusive, list none.
```

Data, in this order:

```text
Findings:
F1, from the logs worker: <statement>
  quote from E152: <quote>

Could not be checked:
<one gap text per line, or "nothing">

Background:
<describe_alert>
```

The answer has the fields `explanation`, `cause`, `findings`, in this order. `cause` is one of the 8 allowed pairs in the form of `describe_cause`, or `inconclusive`.

- [ ] **Step 1: Write the failing tests.** `test_prompts.py` checks the layout of `describe_findings` above. In `test_synthesizer.py`:

| Test | Assertion |
|---|---|
| `test_a_backed_cause_becomes_a_draft` | The draft has the cause, the explanation and the labels; no reason |
| `test_the_prompt_lays_out_findings_gaps_and_alert` | The user message equals the layout above |
| `test_the_schema_allows_only_these_causes_and_labels` | `enum` of `cause`: the 8 pairs and `inconclusive`, written out in the test. `enum` of the items of `findings`: exactly the labels |
| `test_without_findings_the_model_is_not_asked` | `no_findings`, no request |
| `test_inconclusive_is_no_cause_found` | `no_cause_found`, no draft, also if the answer lists findings |
| `test_an_unknown_finding_is_an_invented_reference` | `["F1", "F9"]`: `invented_reference`, no draft |
| `test_a_finding_named_twice_counts_once` | `["F1", "F1"]`: the draft holds `["F1"]` |
| `test_a_cause_that_is_not_backed_keeps_its_draft` | `bad_deploy of payments` from logs: `not_backed_by_needed_source`, with the draft |
| `test_a_failed_model_is_a_failed_synthesizer`, for no JSON, a cause without findings, an unknown cause, 5 findings, an explanation of 301 characters, a refused connection, no answer in time and `RuntimeError("password=abc")` | `synthesizer_failed`, no draft; `password=abc` only in the log |
| `test_a_cancelled_synthesizer_is_not_a_failure` | `CancelledError` |
| `test_hidden_instructions_stay_in_the_data`, in a statement, a quote and a gap | In the user message, never in the system message |

- [ ] **Step 2: Run** `uv run pytest tests/test_synthesizer.py tests/test_prompts.py`. Expected: fail.
- [ ] **Step 3: Implement.** The answer type refuses an unknown cause and a cause without findings through Pydantic validators, so both arrive as a malformed answer. Order of the checks: no findings, model, `inconclusive`, unknown label, `is_backed`. One `except Exception` around the step logs `synthesizer failed`; `ModelFailedError` is already logged by the call and needs no traceback.
- [ ] **Step 4: Run again**, with Ruff and ty. Expected: pass.

---

### Task 4: Judge

**Files:** Create `judge.py`, `tests/test_judge.py`. Modify `citations.py`, `prompts.py`, `evidence_collection.py`, `tests/test_citations.py`.

**Consumes:** `Conclusion`, `label_findings`, `describe_cause`, `describe_findings`, `CAUSE_DEFINITIONS`, `Dependencies` from `workers.py`.

**Produces:**

```python
# citations.py; is_citation_valid uses it too
async def find_cited_evidence(sessions: Sessions, investigation_id: UUID, citation: Citation) -> Evidence | None

# prompts.py; moved from evidence_collection.py
EVIDENCE_BUDGET_CHARACTERS = 10_000

# judge.py
async def judge_conclusion(
    dependencies: Dependencies, investigation_id: UUID, alert: Alert,
    results: Sequence[WorkerResult], conclusion: Conclusion,
) -> Conclusion
```

Instructions, followed by `CAUSE_DEFINITIONS` and `UNTRUSTED_DATA_RULE`:

```text
You check the conclusion of an incident investigation in a shop before an engineer relies on it.
checkout takes orders and stores them in a database. payments charges them through an outside
provider. Assume that the conclusion may be wrong. For each cited finding, compare every number,
time, order of events and name in it with the evidence, and say whether what it states is true. It
is false if a number, time, order of events or name in it is wrong. It is not false because a quote
could be better chosen or because it leaves something out. Then say whether the evidence shows this
cause, and not only a symptom or another cause.
```

Data, in this order:

```text
<describe_evidence of each cited piece, once>

The conclusion to check:
Cause: provider_outage of provider
Explanation: <explanation>
Cited findings:
<describe_findings of the named ones>

<describe_alert>
```

The answer, in this order: `findings` (each `finding`, `comparison`, `supported`), `reason`, `cause_supported`. The labels are the `enum` of `finding`.

- [ ] **Step 1: Write the failing tests**, with evidence saved in a real PostgreSQL:

| Test | Assertion |
|---|---|
| `test_an_accepted_draft_stays_as_it_is` | The same conclusion comes back |
| `test_the_prompt_holds_the_full_evidence_once` | Two findings that cite the same piece: the user message equals the layout above |
| `test_a_refused_draft_keeps_the_cause`, for an unsupported cause | `rejected_by_judge`, the draft, and `reason` as `judge_reason` |
| `test_a_false_finding_refuses_the_draft` | `cause_supported` true, `F2` false, reason `The evidence shows the outage.`: `rejected_by_judge`, and `judge_reason` is the comparison for `F2` |
| `test_a_finding_judged_true_and_false_is_false` | The same label twice: `rejected_by_judge` |
| `test_a_missing_judgement_is_a_failed_judge` | One of two findings judged: `judge_failed`, with the draft. Also for an unknown label |
| `test_evidence_over_the_budget_is_not_sent`, for 10,000 and 10,001 characters in two pieces | Sent; not sent and `judge_failed` |
| `test_missing_evidence_is_a_failed_judge` | A cited ID that is not in the table: `judge_failed`, no request |
| `test_a_conclusion_with_a_reason_is_not_judged`, for each `InconclusiveReason` | The same conclusion, no request |
| `test_a_failed_model_is_a_failed_judge`, the failures of Task 3 that apply | `judge_failed`, with the draft |
| `test_a_lost_database_is_a_failed_judge` | Table dropped: `judge_failed` |
| `test_a_cancelled_judge_is_not_a_failure` | `CancelledError` |
| `test_hidden_instructions_stay_in_the_data`, in the evidence and in the explanation | In the user message, never in the system message |

- [ ] **Step 2: Run** `uv run pytest tests/test_judge.py tests/test_citations.py`. Expected: fail.
- [ ] **Step 3: Implement.** The judged labels must equal the named ones. One `except Exception` around the step logs `judge failed`.
- [ ] **Step 4: Run again**, with Ruff and ty. Expected: pass.

---

### Task 5: The report, stored and in the graph

**Files:** Create `report.py`, `report_text.py`, `report_storage.py`, `migrations/versions/0002_create_report.py` and tests for the three modules. Modify `investigator.py`, `state.py`, `migrations/env.py`, `tests/test_investigator.py`, `tests/test_state.py`, `tests/test_database.py`.

**Consumes:** everything above.

**Produces:**

```python
# report.py
def build_report(
    investigation_id: UUID, alert: Alert, results: Sequence[WorkerResult], conclusion: Conclusion
) -> Report

# report_text.py
def to_text(report: Report) -> str

# report_storage.py
class SavedReport(Base):   # table "report"
    investigation_id: UUID (primary key); content: JSONB; saved_at: timestamptz, default now()
async def save_report(sessions: Sessions, report: Report) -> Report        # returns the stored one
async def find_report(sessions: Sessions, investigation_id: UUID) -> Report | None

# investigator.py
class ReportFailedError(Exception)   # "The report could not be written or saved"
Investigator.start(...) -> Report
Investigator.resume(...) -> Report

# state.py; replaces to_result and InvestigationResult
def finished_report(state: InvestigationState) -> Report   # InvalidStateError without one
```

- [ ] **Step 1: Write the failing tests for building and printing.**

| Test | Assertion |
|---|---|
| `test_an_accepted_draft_is_the_likely_cause` | Cause, explanation, confidence from `confidence_in`, named findings in `supporting_findings`, all others in `other_findings` |
| `test_an_inconclusive_report_keeps_everything`, for each `InconclusiveReason` | Its reason, all findings in `other_findings`, all gaps, `unconfirmed_cause` exactly if there is a draft |
| `test_a_worker_without_findings_and_gaps_found_no_problem` | Only that worker is in `workers_without_problems` |
| `test_each_worker_must_have_one_result` | The four cases of `test_a_result_needs_a_plan_and_each_worker_once` that concern results: `InvalidStateError` |
| `test_model_texts_are_cleaned`, for a statement, the explanation, the judge's reason and a gap | `password=abc\x00\x1b[31m` leaves neither `abc` nor a control character |
| `test_a_statement_that_cleaning_makes_longer_is_kept` | 200 characters that end in ` pwd=a`: the full cleaned statement |
| `test_a_quote_only_gets_single_spaces` | `Authorization:\x0b[secret removed]` becomes `Authorization: [secret removed]` |

`test_report_text.py` compares whole texts: one likely cause, one refused by the judge, one without findings but with a gap, one where everything was checked. The form:

```text
Likely cause: provider outage (provider). Confidence: high
The payment provider reports a major outage and did not answer charge requests, so orders failed.

Alert: OrdersFailing, checkout, started 2026-12-24T08:34:38.413Z

Evidence:
- The payment provider did not respond during the period of checkout failures. (logs)
  [E152] "152 x error: provider did not respond"

Other findings:
- Checkout failed 83% of requests. (metrics)
  [E150] "83% failed"

Checked, no problem found: deploys

Could not check:
- 1 finding was dropped, because a citation in it failed the check (logs)

Next step: Confirm the outage with the provider before switching to another one.
Investigation: 63b2b6c0-fd15-4034-9393-8afa74a79e67
```

An inconclusive report starts as below, and its list of findings is headed `Findings:`. The second line appears only with an unconfirmed cause, and the third only with a judge's reason. Sections without content are left out. `_` in a name is printed as a space.

```text
Inconclusive: The judge did not accept the conclusion.
Considered, not confirmed: provider outage (provider)
The judge's reason: <judge_reason>
```

| Reason | Sentence |
|---|---|
| `no_findings`, no gaps | Every source was checked, and no problem was found. |
| `no_findings`, with gaps | There are no findings, and not everything could be checked. |
| `no_cause_found` | The findings do not show a cause. |
| `synthesizer_failed` | The step that draws a conclusion failed. |
| `invented_reference` | The conclusion named a finding that does not exist. |
| `not_backed_by_needed_source` | The evidence needed to confirm this cause is missing. |
| `rejected_by_judge` | The judge did not accept the conclusion. |
| `judge_failed` | The conclusion could not be judged. |

| Category | Next step |
|---|---|
| `provider_outage` | Confirm the outage with the provider before switching to another one. |
| `bad_deploy` | Compare the time of the deploy with the start of the failures before rolling it back. |
| `database_failure` | Check that the database runs and accepts connections before restarting anything. |
| `service_down` | Check whether the service is running. Broken monitoring looks the same. |
| `traffic_spike` | Find out where the extra requests come from before adding capacity. |
| Inconclusive | Look at any findings and gaps above, and check those sources by hand. |

- [ ] **Step 2: Implement `report.py` and `report_text.py`.** Cleaning happens here and nowhere else, once per text. Run their tests. Expected: pass.
- [ ] **Step 3: Write the failing storage tests.** `test_report_storage.py`: both outcomes are read back equal; saving a different report under the same ID returns and keeps the first; an unknown ID gives `None`. `test_database.py`: the version is `0002`, the table `report` exists, a second run keeps a row in it, and upgrading from `0001` keeps a row in `evidence`.
- [ ] **Step 4: Implement** the migration and the storage. `INSERT ... ON CONFLICT DO NOTHING`, then read. `env.py` imports `SavedReport`'s module, or Alembic does not know the table. Run the tests. Expected: pass.
- [ ] **Step 5: Write the failing graph tests.** Existing tests that read `result.results` now read the report's gaps and `workers_without_problems`. New ones, against a real PostgreSQL:

| Test | Assertion |
|---|---|
| `test_a_run_returns_and_stores_a_report` | A provider outage with findings from logs and provider status: `high`, and `find_report` returns the same report |
| `test_the_synthesizer_runs_once_after_all_workers` | One request with `cause` in its schema, after the last worker's request, holding the findings of all four |
| `test_the_judge_is_not_asked_without_need` | A draft that is not backed: no request with `cause_supported` |
| `test_no_original_error_is_saved`, for the synthesizer, the judge and saving the report failing with `password=hunter2` | No column of the checkpoint tables contains `hunter2`. The first two give a report, the third `ReportFailedError` |
| `test_a_run_stopped_after_saving_can_be_resumed` | Cancel after the row exists and before the step ends: `resume` returns the first report, and there is one row |
| `test_an_investigation_without_a_report_cannot_be_read` | A finished state without a report: `InvalidStateError` |
| `test_each_report_is_logged_once` | One entry `report saved` with `outcome`, `category`, `component`, `confidence`, `reason`, `findings`, `gaps`, and no statement or quote |

- [ ] **Step 6: Implement the graph.** Nodes `synthesizer`, `judge` and `reporter`, each inside `_log_context`. `add_edge([worker.value for worker in Worker], "synthesizer")`, then one edge each. The judge's node always writes `conclusion`, changed or not. `reporter` builds, saves, logs, and turns any `Exception` into `ReportFailedError` `from None`. It logs only the error's type name, because a database error repeats the report and the address. Delete `to_result` and `InvestigationResult`.
- [ ] **Step 7: Run the full test suite**, Ruff and ty. Expected: pass.

---

### Task 6: The command

**Files:** Modify `cli.py`, `json_logging.py`, `compose.yaml`, `Makefile`, `tests/test_cli.py`, `tests/test_json_logging.py`.

**Consumes:** `Investigator`, `to_text`, `create_http_client`, `SourceTools`, `create_chat_model`, `LanguageModel`, `open_checkpointer`, `Dependencies`, `DATABASE_URL_FROM_ENVIRONMENT`.

**Produces:**

```python
# json_logging.py
def configure_logging(output: TextIO | None = None) -> None      # None means standard output

# cli.py
@asynccontextmanager
async def _open_investigator(connections: _Connections) -> AsyncGenerator[Investigator]
@app.command()
def investigate(alert, service, summary, source_tools_token, source_tools_url, ollama_url, ollama_model, started_at=None)
```

Options `--alert`, `--service`, `--summary`, `--started-at`; the rest from `SOURCE_TOOLS_TOKEN`, `SOURCE_TOOLS_URL`, `OLLAMA_URL`, `OLLAMA_MODEL`. `_Connections` is a frozen dataclass of those four.

- [ ] **Step 1: Write the failing tests**, with `CliRunner`. For a run that gets far enough, monkeypatch `cli._open_investigator` with one that uses the fakes and `migrated_database_url`, with an engine created inside the command's event loop.

| Test | Assertion |
|---|---|
| `test_prints_only_the_report` | Exit code 0; standard output is `to_text` of the stored report plus a line break; every line of standard error is JSON, and the first names the investigation's ID |
| `test_an_inconclusive_report_is_a_success` | Exit code 0 |
| `test_a_failed_planner_gives_no_report` | Exit code 1, empty standard output, and standard error ends with `There is no report, because the investigation failed.` |
| `test_a_database_that_is_down_gives_no_report`, with the real `_open_investigator`, `PGHOST=127.0.0.1`, `PGPORT=1`, `PGPASSWORD=hunter2` | The same, and neither `hunter2` nor `127.0.0.1` in the output |
| `test_needs_each_option`, for the alert, service, summary and token, each missing and empty | Exit code 2 and the option's name. `_open_investigator` is not called |
| `test_refuses_a_start_time`, for `2026-12-24T08:52:52`, `2026-12-24`, `yesterday` and one minute from now | Exit code 2, not called |
| `test_the_start_time_defaults_to_now` | The report's alert started within 5 seconds of now |
| `test_logs_can_go_to_another_output`, in `test_json_logging.py` | With `sys.stderr`: nothing on standard output |

- [ ] **Step 2: Run** `uv run pytest tests/test_cli.py tests/test_json_logging.py`. Expected: fail.
- [ ] **Step 3: Implement.** `--started-at` uses `typer.Option(parser=...)` on `datetime.fromisoformat`, raising `typer.BadParameter`. The engine is `create_async_engine(DATABASE_URL_FROM_ENVIRONMENT, hide_parameters=True)`, because the parameters are evidence, and is disposed at the end. The command logs `investigation started` with the new `uuid4`, and catches `Exception` around opening and running: it logs `investigation failed` with the error's type name only, because a connection error names the host, prints the fixed sentence with `typer.echo(..., err=True)` and exits with 1.
- [ ] **Step 4: Add the service** to `compose.yaml`:

```yaml
  # Runs one investigation and exits. Only "make investigate" starts it. It depends on nothing,
  # because Compose would start a stopped service and so hide the failure.
  investigator:
    <<: *investigator-service
    profiles: [investigate]
    command: investigate
    environment:
      SOURCE_TOOLS_TOKEN: ${SOURCE_TOOLS_TOKEN:?add it to .env, see .env.example}
      SOURCE_TOOLS_URL: http://source-tools:8000/mcp
      OLLAMA_URL: http://ollama:11434
      OLLAMA_MODEL: ${OLLAMA_MODEL:-qwen3.5:9b}
      PGHOST: postgres
      PGUSER: investigator
      PGDATABASE: investigator
      PGPASSWORD: *investigator-password
    restart: "no"
```

- [ ] **Step 5: Add the target** to the `Makefile` and to `.PHONY`, and let `lint` check every profile with `--profile '*'` instead of `--profile setup`:

```make
# From the environment, where make puts them, so that the shell does not run what a summary contains.
# -T, because a terminal would mix the log into the report.
investigate: ## Investigate an alert: ALERT=OrdersFailing SERVICE=checkout SUMMARY="83% of orders are failing" [STARTED_AT=2026-12-24T08:52:52Z]
	@docker compose run --rm -T investigator investigate --alert "$$ALERT" --service "$$SERVICE" \
		--summary "$$SUMMARY" $(if $(STARTED_AT),--started-at "$$STARTED_AT")
```

- [ ] **Step 6: Run the tests, then the full gate.** Expected: pass. `make investigate` without variables exits with 2 and names `--alert`.

---

### Task 7: Acceptance and documents

**Files:** Modify the spec, the parent design, `docs/decisions/0002-failures-are-data.md`, `README.md`, `CLAUDE.md`, `docs/PROGRESS.md`.

- [ ] **Step 1: Start it on the existing database** (item 2). Count the rows of `evidence`, run `make up` twice, and see the table `report`, the same rows and version `0002`.
- [ ] **Step 2: Run the acceptance items**, one after another, because they share a GPU and a demo. Note each result for the PR as it was. Start every stopped service again before the next item. In this order, because a recorded deploy stays in the history that every run within 24 hours reads:

| Order | Item | How |
|---|---|---|
| 1 | 5, no outage | At least 15 minutes after the last outage. Note any deploy of the last 24 hours |
| 2 | 3, outage | `make break-provider`, wait 90 seconds, five runs. From the logs: outcome, time per run, tokens per call, largest prompt |
| 3 | 9, by hand | For one accepted report of these: each quote in `evidence`, and the JSON in `report` against the printed text |
| 4 | 7, two sources down | During the outage. Loki: stop `loki`. The status page: the provider serves it and must keep failing charges, so cut only `source-tools` off, with an override file in the scratchpad that sets its `PROVIDER_URL` to `http://provider:9` |
| 5 | 8, model down | During the outage. Stop `ollama` at the fourth `worker finished` |
| 6 | 6, service down | `make restore-provider`, wait 15 minutes, stop `payments`, wait 90 seconds |
| 7 | 10, database down | Stop `postgres`, run the `docker compose run` command itself to see exit code 1, and search the whole output for the password and `postgres` |
| 8 | 4, misleading deploy | `make record-deploy SERVICE=payments VERSION=1.4.2`, wait 20 minutes, `make break-provider`, wait 90 seconds, five runs, `make restore-provider` |

The largest prompt plus 2,048 must stay below 8,192 tokens, because Ollama cuts a longer one silently. If a prompt or a rule has to change, repeat items 3, 4 and 5. If a report names a wrong cause, or a result contradicts the spec, stop and report it instead of rewording the item.

- [ ] **Step 3: Update the documents** that the spec lists. Write [Changes to the spec](#changes-to-the-spec) and the measured results into the spec, and mark it approved. The README's example report is a real one from item 3. Tick task 6 in `docs/PROGRESS.md`.
- [ ] **Step 4: Final check.** Run the full gate, then `git add -AN && uv run pre-commit run --all-files`. Expected: all pass, gitleaks included.
- [ ] **Step 5: Report that the work is ready, with the acceptance results, and wait for the user's approval.** Do not commit before it.

---

### Task 8: Pull request (after approval)

- [ ] **Step 1: Commit**, each with the attribution line the session gives:
  1. `docs: add synthesizer, judge and report spec and plan`
  2. `feat: add synthesizer, judge and stored report` (Tasks 1 to 5)
  3. `feat: add the investigate command` (Task 6, documents, task 6 ticked)
- [ ] **Step 2: Check a fresh clone** (item 1). Clone the branch into the scratchpad and run `make install && make check`. Expected: passes. Delete the clone.
- [ ] **Step 3: Rebase on `origin/main`, push, and open the PR** with what was added and each acceptance result.
- [ ] **Step 4: Review.** Run `/clean-code:review <pr> --fix`, rerun the full gate and any affected acceptance item, then commit all fixes as one commit and push. No findings means no commit.
- [ ] **Step 5: Report the PR link and stop.** Do not merge until told to.
