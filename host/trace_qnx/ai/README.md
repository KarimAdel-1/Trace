# trace_qnx.ai: optional AI assist

An OpenAI model helps with three jobs. It never decides a verdict.

| Function | Purpose |
|---|---|
| `explain_violation(run, events, violation_seq, *, contract=None, workspace=None)` | Explains a violation. Every claim cites evidence `seq`s, and the citations are checked deterministically. |
| `draft_contract(requirements, header=None)` | Turns requirements and/or a C header into contract YAML, then validates it with `trace_qnx.contracts.compile_yaml` (up to 2 repair rounds). |
| `propose.propose_change(facts, *, client)` | Proposes the next experiment for `trace fix`: priorities to change and a prediction per deadline. [`fix.py`](../fix.py) checks it, runs it and lets the contracts decide. |
| `is_enabled()` / `model_name()` | Studio and `/api/status` use these. |
| `AIError` | `.status` gives the HTTP status, `.code` a stable reason and `.to_dict()` the `{"error": ...}` body. |

## Configuration
The CLI reads these from the environment or from a `.env` file (the first one found walking up from the current directory or the workspace, not past the repository root). A variable already set in the environment wins.

- `OPENAI_API_KEY` turns AI assist on (the `openai` package must also be installed). The key is never logged.
- `TRACE_AI_MODEL` defaults to `gpt-6.2-sol`.
- `TRACE_AI_EFFORT` can be `low`, `medium`, `high` (default), `xhigh` or `max`.
- `TRACE_AI_TIMEOUT_S` defaults to 180.

## How it works
- **Responses API, not stored.** Requests are streamed with `store=false`.
- **Structured outputs.** Results come back through `text.format` (a strict JSON schema).
- **Prompt caching.** The persona and the format spec are static `instructions`, so the API can cache that prefix. Run data goes only in `input`.
- **Bounded evidence pack.** The pack contains:
  - the violation and the events it cites (full payloads)
  - the msg/reply partners of those events, matched by `corr`
  - a ±100 ms window of events on the same service (up to 60)
  - nearby violations (up to 10)
  - component, mark, fault and run boundary events
  - component priorities: from the launch config, from spawn and as observed on sends
  - what every other component was doing while the request waited, and all priorities in the system
  - the kernel schedule measured by `trace why`, when the run has a kernel trace
  - exact latency statistics
  - the relevant contract excerpt. It comes from `contract=`, from `workspace=`, from `run["workspace"]` or from `TRACE_WORKSPACE`, or from the cwd if it looks like a workspace. If none of these is found, the excerpt is left out.
- **Validation.** Citations outside the pack are dropped. Hypotheses left with no valid citation become `low` and are marked `uncited: true`. Facts with no valid citation are removed. Inline `[#n]` references outside the pack are rewritten to `[#n not in evidence]`. The counts are reported under `validation`.
- **Disclaimer.** Every explanation carries `AI-generated hypothesis. Verify against the cited evidence.`
