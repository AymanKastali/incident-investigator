# 2. Treat worker failures as data

Date: 2026-12-23

**Decision.** A failed worker returns a gap, such as "status page timed out", as an ordinary result. It never lets the error escape. Invented evidence is caught by plain code, not by a model.

**Why.** LangGraph applies the results of parallel workers [all or nothing](https://docs.langchain.com/oss/python/langgraph/graph-api-control-flow). In a test on version 1.3.6, one failing worker failed the whole run. With an `error_handler` on the node, the other workers' results were kept and only the failed worker was retried.

A model checking another model can make the same mistake. Looking for an exact quote in stored text cannot.

**Consequences**

- The report can always say what was not checked.
- The citation check proves that a quote is real, not that it supports the claim. The judge covers that.
- Workers must be async, because LangGraph node timeouts require it.
- Progress is saved to PostgreSQL after each step. Resumed steps can run twice, so saving results must be safe to repeat.
