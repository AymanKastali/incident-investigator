# 2. Treat worker failures as data

Date: 2026-12-23. Changed 2026-12-24: workers catch their own errors, and calls have our own time limits.

**Decision.** A failed worker returns a gap, such as "status page timed out", as an ordinary result. It never lets the error escape. Invented evidence is caught by plain code, not by a model.

**Why.** LangGraph applies the results of parallel workers [all or nothing](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow). In a test on version 1.3.6, one failing worker failed the whole run. With an `error_handler` on the node, the other workers' results were kept and only the failed worker was retried.

Workers still catch their own errors instead of using `error_handler`. LangGraph saves an error that leaves a node in the checkpoint, word for word, with any address or password in it, and the handler runs only after that.

A model checking another model can make the same mistake. Looking for an exact quote in stored text cannot.

**Consequences**

- The report can always say what was not checked.
- The citation check proves that a quote is real, not that it supports the claim. The judge, a model, covers that, and is weaker. In the trials for task 6 it refused every planted wrong cause and invented statement, but it accepted one wrong cause, and it called a finding with a wrong duration true 3 times out of 8. So code, not the judge, decides which sources a cause needs and how confident a report may be, and the report prints the quotes for the reader. See the [measurements](../superpowers/specs/2026-12-24-synthesizer-judge-report-design.md#tried-while-writing).
- Each tool call and each model call has its own time limit, and there is no LangGraph node timeout: that would count the time a worker waits for the GPU.
- Workers are async, so that they run at the same time and a call can be stopped at its limit.
- Progress is saved to PostgreSQL after each step. Resumed steps can run twice, so saving results must be safe to repeat.
