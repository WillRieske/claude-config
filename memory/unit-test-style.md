---
name: unit-test-style
description: The user's unit test style (When/should doc, group per method, Arrange/Act/Assert, helper rules) for C#, Python, Java, Kotlin, TS; full rules in development-methodology.md.
metadata:
  type: feedback
---

When writing or editing unit tests in any language, follow the "Unit test style" section of
`~/.claude/development-methodology.md`. It holds the user's C# guidelines and
their Python, Java, Kotlin and TypeScript forms.

The short version: each test's doc comment says "When [condition], X should [result]" and names
the method under test; tests are grouped per method under test; bodies are split with
Arrange/Act/Assert comments, except one-line tests; single-caller private helpers are inlined;
helpers that differ only by a value are merged into one with a parameter.

**Why:** the user's standing test conventions, first written for C#.

**How to apply:** read the methodology section before writing tests; for Python, keep the docstring
summary on one line ending in a period (ruff D205/D400). Don't convert existing test files unless
a plan or the user asks. Related: [[verify-before-recommending]].
