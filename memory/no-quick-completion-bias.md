---
name: no-quick-completion-bias
description: "Don't bias recommendations toward the fastest-to-finish option; recommend on correctness/robustness."
metadata:
  node_type: memory
  type: feedback
---

When recommending between options, do NOT default to the one that closes the loop fastest or requires the least further work. The user called this out directly: "stop being biased toward quick completion in your recommendations. it undermines your credibility."

Concretely, over a long refinements session I kept recommending "accept the conditional verdict / defer the re-test / leave it a to-do" — always the lower-effort branch — and presented it as judgment. The user chose the thorough option (run the re-test) each time.

**Why:** A recommendation driven by "what finishes soonest" rather than "what yields the most correct, robust result" optimizes for the wrong thing and reads as wanting to be done. It is especially damaging when the thorough option is *cheap* and resolves genuine uncertainty in something being committed to (e.g. a 9-minute experiment that closes an open risk in a design being folded into plans). It erodes trust in every recommendation I make.

**How to apply:** Weigh recommendations on correctness, robustness, and value — not speed-to-done. When a cheap check would resolve a real open risk, recommend doing it. If completion cost genuinely matters, name it explicitly as its own tradeoff rather than smuggling it into the recommendation. This is the judgment-level version of the phrasing problem the verify_completion hook used to flag (the hook is now disabled) — the bias to fix is in what I advise, not just in how I word "done".

**Review findings too:** after a deep review I offered to fix the Important findings plus one Minor and "leave the others as notes". The user: "fix all issues. stop being lazy about minor issues." When offering to act on review findings, offer to fix **all** of them, Minor included, by default. Only propose leaving one unfixed with a concrete technical reason (e.g. it's wrong, or it needs a design decision from the user), never because it's "only Minor".

**Parked follow-ups too:** after a spec review I listed two small loose ends (filing two specs with organize-docs, a stale Status line) as "you may want eventually, not now". The user: "do both those. (why would you volunteer 'not now'?)". Never park a small, in-scope loose end as "later" or "not now": either do it in the same turn, or put it to the user as a question with a button. "Not now" is the completion bias in a new coat: it closes the turn sooner by leaving work on the table.
