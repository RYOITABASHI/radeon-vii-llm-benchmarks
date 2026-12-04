# Grading

## Agent bench (`benchmarks/agentbench_run.py`, `agentbench_fix.py`)

Each of the 8 task types defines its own mechanical verification: after the agent
finishes, a per-task checker inspects the resulting files / state in the task's
working directory (e.g. renamed files, edited contents, computed totals) and
returns pass/fail. There is no LLM judge and no human scoring.

- A trial counts as passed only if the checker passes.
- `passed_first_try` and `passed_after_retry` are recorded separately in the
  staged harness (`agentbench_fix.py`); a retry re-sends only the step that
  returned HTTP 500 and never re-executes a completed tool call.
- Request errors (HTTP 500, truncation) are recorded distinctly from wrong
  content in `results.jsonl`.

## Model bench (`benchmarks/modelbench_run.py`)

15 fixed questions (arithmetic, instruction following, tool-call format, JSON
format, summarization). Answers are checked mechanically per question type;
truncation at the output-token limit is recorded separately from wrong content.
