---
name: prefer-plain-words-over-coined-terms
description: Name simple concepts with plain everyday words, not coined or jargon terms; glossary proposals included.
metadata:
  type: feedback
---

When naming a concept (glossary entries, identifiers, prose), use the plainest everyday phrase that says what it is, not a coined or field-jargon term. Keep a technical term only when outside tools force it (a library's API, a published method name), and then define it plainly; when using a named method, write its full name ("reciprocal rank fusion"), not a clipped one ("fusion").

**Why:** in a round of glossary proposals the user pushed back on a coined name for "the search found nothing" (why not "not found"?), a clipped method name (use the full name), and an invented label for a sample of answers graded by hand (they offered "manual-graded answer sample"), and said my writing needs to be clearer. They find invented terms for simple ideas a burden, not a help.

It happened again later in a second glossary: a made-up place name where the platform already has a standard one, "baseline" for a saved inventory, "manifest" for a file-hash list, "tick" for one pass of a check loop, "retargeting"/"tracking" in an explanation. The user: I "pull in semi-random words" when "simply chaining together a couple existing or well-known words" says it more clearly, worse at high effort. Names they accepted were plain chains such as "approved file hashes" and "marker file"; they liked "log-only mode".

**How to apply:** before proposing a term, ask whether a plain phrase already says it; offer that first. Build names by chaining two or three ordinary words that say what the thing holds or does ("approved file hashes"), or use the existing well-known name for it. Don't adopt a word just because the code or spec happens to use it. Treat a metaphor (heartbeat, tick, baseline) or a jargon verb (retarget, track) as suspect, and in explanations say the concrete action instead ("edit the shortcut", "save its hash and compare"). Say where a term comes from (spec, library) instead of presenting it as necessary. Related: [[plain-explanations-concrete-story]].
