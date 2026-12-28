# Dispatch policy

Every subagent dispatch names its model. An omitted model is a bug: it inherits the session model (often Opus), and cost scales with context size × turn count.

## Pinned models

Aliases are pinned in `~/.claude/settings.json` → `env` (2026-09-22; sonnet and haiku bumped to 5.5 on 2026-10-21). Bump them here and there together when new models ship; `lib/tests/test_dispatch_policy.py` fails if the two disagree.

| Alias | Pinned ID |
|---|---|
| sonnet | claude-sonnet-5-5 |
| opus | claude-opus-5-5 |
| haiku | claude-haiku-5-5 |

**Verification** (a new session is needed, because `env` is read at session start):

- Check: for each alias, dispatch one Agent with that `model` (`"sonnet"`, `"opus"`, `"haiku"`) and the prompt "Reply with only the exact model ID stated in your system prompt." Record the replies and date here.
- Status: PASSED 2026-12-15 for all three pins (the replies were `claude-sonnet-5-5`, `claude-opus-5-5` and `claude-haiku-5-5`). Earlier: PASSED 2026-10-21 for the old sonnet pin (the reply was `claude-sonnet-5`).

## Roles

| Role | Model | Effort | Context budget |
|---|---|---|---|
| Housekeeping (resume scan, manifest marks, extraction fallback) | haiku | low | n/a |
| Spec reviewer (`/review-plan` spec mode, dispatched by `/one-shot`) | opus | high | The spec, the parent-spec sections it amends, and `HEAD` for its claims about existing code. A fresh subagent, never the session that wrote the spec. |
| Plan-section reviewer, consistency pass, synthesis | sonnet | high | A `plan_map` slice plus the relevant known issues. Never the whole plan. |
| Adversarial persona | sonnet; opus only by named exception (typically data integrity), with the cost stated to the user | high | A packet of ≤ ~2,000 body lines; ≤ 3 probes; output piped through `tail -30`; never the full test suite |
| Implementer (via `-will`) | sonnet; haiku for 1–2-file mechanical fixes | default | A task slice plus the as-built notes of earlier tasks touching the same files. Never the whole plan. |
| Fix-loop rounds 4–5 | opus | high | SDD's escalation rule |
| Per-task reviewer (via `-will`) | sonnet; opus when the task touches concurrency or data integrity | high | SDD's review package |
| `/review-will` reviewer | sonnet; opus in deep mode | high | A diff slice plus `plan_map --touching` slices and the divergence index |

**Why the spec reviewer is opus:** a spec is short (a few hundred lines), so the strong model is cheap there, and a design flaw that survives it is paid for later in fix rounds on built code. On 2026-11-09 a same-session spec review caught the factual errors but let three design flaws through (a shooting band beyond the target reach, no friendly-fire rule, a healing arrow that wounds), each found only after the code existed. The plan review stays on sonnet: it checks code and claims against real files, and the plan is several times longer.

**Why the budgets:** every tool call re-sends the agent's whole context. Output from an early whole-plan read or a 2,000-line test log is paid again on every later turn, so context size × turn count, not output length, is what grows a subagent's cost.
