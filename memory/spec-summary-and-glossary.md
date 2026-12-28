---
name: spec-summary-and-glossary
description: "Whenever writing a high-level spec/design doc, put a plain-language summary + a key-terms glossary at the top."
metadata:
  node_type: memory
  type: feedback
---

When creating any high-level spec or design document, add — at the very top, before the technical body — **(1) a simple plain-language summary** (what it's for / what goes wrong without it, no identifiers as sentence subjects) and **(2) a bulleted glossary** giving simple definitions of the key terms the spec uses.

**Why:** The user repeatedly wants specs to be comprehensible to someone who hasn't lived in the codebase; they asked for exactly this (summary + glossary) mid-brainstorm and then asked to make it a standing rule. Follows the same purpose-before-mechanism, consequences-before-names discipline as the `explain-simply` skill.

**How to apply:** Write the summary in the recipe order — what it's for → what goes wrong without it → the core mechanism/decision → recommendation. Keep the glossary to the terms actually load-bearing in that spec, one simple line each (plain meaning, not the formal definition). Do this by default for high-level specs produced via the brainstorming skill and a project's spec/plan workflow, not only when asked.
