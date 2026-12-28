---
name: explain-simply
description: Use when the user asks for something "simply", "plainly", "in plain English", or "concisely"; when they say they don't follow, have no idea what you're talking about, or ask what something means; or when they push back that an explanation was too dense, jargon-heavy, or assumed too much.
---

# Explain Simply

## Overview

Explanations fail on **order and vocabulary**, not length. The instinct on being told "explain it simply" is to shorten — which just produces a shorter unreadable explanation, because the problem was never the word count.

Core principle: **purpose before mechanism, consequences before names.**

## The Recipe

Write these parts, in this order. The order is the technique.

1. **What it's for** — one sentence, zero identifiers. The job this thing does, stated so someone who has never opened the repo understands why it exists at all.
2. **What goes wrong without it** — the failure in terms a person feels ("you end up testing against a situation that can't happen, and it passes, and you feel safe"), not in terms of a stack trace or a test name.
3. **The mechanism** — only the part that bears on the question actually asked. If there's a distinction, name each side in plain words, one line each.
4. **Where the case at hand sits** — the real answer to what they asked.
5. **Why it matters this much and not more** — severity on an axis a person can weigh: loud failure vs. silent failure, blocks work vs. tidiness, gets worse over time vs. stays put.

## Vocabulary rule

An identifier — `FooBar`, `test_the_thing_does_x`, `Resource.DICTIONARY` — may appear as an aside. It may never be the subject of a sentence. If a sentence requires the reader to already know what an identifier means, rewrite it around the concept.

The same goes for house terms: "the faithfulness harness", "by the letter of the rule", "totality", "the vocabulary". If a phrase only means something inside this project, say the thing itself instead of the label for it.

**Exception — glossary terms.** If the project has a `GLOSSARY.md`, its terms are shared, *defined* vocabulary: assume the reader knows them (or can click through), and use them directly instead of inventing a paraphrase. Here, paraphrasing a canonical term into an ad-hoc synonym is the mistake — it's exactly the drift the glossary exists to prevent. The anti-label rule above still applies to every house term that is *not* a glossary term.

## Length is not the lever

Match the original length. Reordering and de-jargoning is the whole edit. "Simply" means *comprehensible*, not *brief* — someone asking for a simple explanation wants to actually understand, which usually costs the same number of words spent differently.

If genuine detail has to go, cut mechanism, never purpose or consequence.

## Open with a glossary key

When the explanation uses glossary terms, list them first — a short bulleted key, one sentence per term, copied from that term's glossary entry (its first sentence). Then write the purpose-first explanation, using those terms without stopping to re-define them mid-sentence.

> **Terms:**
>
> - **Segment** — a dated or titled section of a note; the smallest piece the system tracks.
> - **Window** — the set of segments assembled for one model call.

Lift each bullet verbatim from the glossary — its entries are written summary-first (first sentence stands alone) precisely so this key can be assembled, not re-worded. The key replaces the old habit of glossing every term inline; the prose below it stays clean.

**The key must itself be plain.** Before using a lifted definition, check its wording:

- If it uses another glossary term, add that term to the key too, recursively, until every term the key relies on is defined in it.
- If it uses jargon that is *not* a glossary term (e.g. "provenance edge", "invertible mutation algebra"), the glossary entry itself is too dense. Don't quietly reword it in the key. Tell the user and propose a plainer first sentence for the glossary entry, so the fix lands at the source.

## Quick check

Read it back as someone who knows the general domain but has never seen this codebase:

- Does the first sentence tell them why the thing exists?
- Is there any sentence they'd have to look something up to parse?
- Do they know, at the end, what to do about it?

## Common mistakes

| Mistake | Fix |
|---|---|
| Opening with the distinction ("there are two kinds of X") | Open with what X is for |
| Citing a test or function name as the proof | Say what that test would catch, in words |
| "Defensible by the letter of the rule" | Name the rule in plain words and say what it protects |
| Shortening to simplify | Same length, different order |
| Ending on the mechanism | End on the recommendation |
| Severity as a label ("Minor") | Severity as a consequence ("it breaks loudly, so it can't hide") |
| Paraphrasing a glossary term into an ad-hoc synonym | Use the canonical term — it's shared, defined vocabulary |

## Close with the recommendation

If the question was about something actionable, end by committing to one option and saying why. An explanation that stops at understanding makes them ask "so what should we do?" as a second turn.
