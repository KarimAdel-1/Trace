# keel.ai: optional AI assist

Claude helps with two jobs. It never decides a verdict.

| Function | Purpose |
|---|---|
| `explain_violation(run, events, violation_seq, *, contract=None, workspace=None)` | Explains a violation. Every claim cites evidence `seq`s, and the citations are checked deterministically. |
| `draft_contract(requirements, header=None)` | Turns requirements and/or a C header into contract YAML, then validates it with `keel.contracts.compile_yaml` (up to 2 repair rounds). |
| `is_enabled()` / `model_name()` | Studio and `/api/status` use these. |
| `AIError` | `.status` gives the HTTP status, `.code` a stable reason and `.to_dict()` the `{"error": ...}` body. |

## Configuration
- `ANTHROPIC_API_KEY` turns AI assist on (the `anthropic` package must also be installed). The key is never logged.
- `KEEL_AI_MODEL` defaults to `claude-opus-5-5`.
- `KEEL_AI_EFFORT` can be `low`, `medium`, `high` (default), `xhigh` or `max`.
- `KEEL_AI_TIMEOUT_S` defaults to 180.
- `KEEL_AI_FALLBACKS=0` turns off server-side refusal fallbacks. Fallbacks are on by default for models that support them.

## How it works
- **Structured outputs.** Results come back through `output_config.format` (a JSON schema). Current Opus models reject a forced `tool_choice`, and the schema gives the same guarantee.
- **Prompt caching.** The persona and the format spec are static system blocks with a cache breakpoint. Run data goes only in the user turn.
- **Bounded evidence pack.** The pack contains:
  - the violation and the events it cites (full payloads)
  - the msg/reply partners of those events, matched by `corr`
  - a ±100 ms window of events on the same service (up to 60)
  - nearby violations (up to 10)
  - component, mark, fault and run boundary events
  - component priorities: from the launch config, from spawn and as observed on sends
  - exact latency statistics
  - the relevant contract excerpt. It comes from `contract=`, from `workspace=`, from `run["workspace"]` or from `KEEL_WORKSPACE`, or from the cwd if it looks like a workspace. If none of these is found, the excerpt is left out.
- **Validation.** Citations outside the pack are dropped. Hypotheses left with no valid citation become `low` and are marked `uncited: true`. Facts with no valid citation are removed. Inline `[#n]` references outside the pack are rewritten to `[#n not in evidence]`. The counts are reported under `validation`.
- **Disclaimer.** Every explanation carries `AI-generated hypothesis. Verify against the cited evidence.`
