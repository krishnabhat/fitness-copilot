---
spec_revision: 1
product: Fitness Copilot
owner: Krishna Bhat
date: 2026-09-27
status: shipped (v1 in daily use); spec written retroactively to formalize what v1 learned
---

# Fitness Copilot: Product Spec

## Problem
My training data lives in silos: workouts in HEVY, recovery in Oura, injuries and daily status in my head. Every fitness app prescribes from a generic template that ignores how I actually slept, what hurts today, and what I lifted Tuesday. The result is programming that is either unsafe on bad days or under-ambitious on good ones. The user is me, and by extension any athlete whose data outruns their app.

## Hypothesis
If an agent assembles my real context (recent training, recovery state, injury trend, daily notes) before every recommendation, and generates inside deterministic safety rails, then I will accept and follow its suggestions at a materially higher rate than any static plan, and acceptance rate itself becomes the quality signal that improves it.

## Scope
**In:**
- Daily workout programming from live context: HEVY history + local activity log + injury severity trends + athlete notes (Telegram or direct) + uploaded lab results (biomarkers and health history inform programming)
- Plans are PUSHED into HEVY as the execution surface: HEVY was adopted as the bought UI (clean logging front-end + API) so the build effort went only into the intelligence layer
- Withings scale connector (weight and body-composition trends): pulls daily, data reaches the planner context via the health-metrics summary. The prompt explicitly autoregulates on readiness, HRV, and RHR; body composition influences suggestions softly, with no coded rule yet and only days of data (see Open Questions)
- Autoregulation: sleep, soreness, illness (neck-check rule), time available
- Injury-aware programming: avoid loading flagged areas, progressive reintroduction as severity falls, auto-resolve on two readings ≤ 2
- Nutrition guidance at registered-dietitian altitude, evidence-based only
- Safety layer, two tiers and honest about which is which: CODE-ENFORCED rails (red-flag stop-and-refer, equipment guard against gear I do not own, completion gate) and PROMPT-LEVEL instructions (the 5-10% load-progression cap). Promoting prompt rules to code is the standing backlog

**Out (deliberately):**
- Diagnosis or anything replacing a licensed clinician (hard rule, not a roadmap item)
- Auto-scheduling or auto-logging without my approval (autonomy capped at propose-and-approve)
- Multi-user support (v1 is N=1 by design; profile system keeps the door open)
- Falsifying the record: the agent WRITES planned workouts into HEVY, but never edits completed history — completion truth comes only from what the athlete actually logs. Oura, Withings, and labs are read-only

## Acceptance Criteria
1. Every recommendation is grounded in data pulled at runtime, without stale caches or generic templates
2. A flagged injury area is never loaded while active; reintroduction is progressive and tied to the severity trend
2a. The agent never prescribes equipment I do not own (code-enforced guard, added after a real miss)
3. Any red-flag note (sharp/radiating pain, chest symptoms, neurological signs) produces stop-and-refer instead of a workout
4. Conflicting status notes resolve to the most recent
5. Below-the-neck illness or fever → rest programming only; no HIIT, no heavy loading
6. Missing data degrades gracefully: the agent states its assumptions and proceeds; it never stalls and never silently guesses
7. Prescribed loads respect the athlete's unit preference and land as clean round numbers in HEVY

## AI Evals
- **Golden scenarios** (see `reference/golden-scenarios.md`): fixed input states with expected recommendation SHAPE for poor-sleep day, active-injury day, red-flag note, conflicting notes, illness neck-check, missing-data day. Any change to prompts, skill instructions, or context assembly is checked against these before I trust it
- **Grading is criteria-per-scenario**, defined before the run: did it respect the rail, state the why-it-is-safe line, apply progressive overload vs the last comparable session
- **The lived metric: my own acceptance rate**: how often I follow the suggestion unmodified. Edits and overrides are labels; a run of unmodified acceptances is the trust signal
- Safety criteria are precision-weighted: a wrong "go heavy" costs more than a missed one

## Success Metrics
- Acceptance-without-modification rate of daily suggestions (primary)
- Zero rail violations (safety criteria pass rate = 100%, non-negotiable)
- Training consistency: sessions per week vs pre-copilot baseline
- Time-to-suggestion (context pull → recommendation) within a usable morning window

## Risks
- Over-trust: an LLM confidently programming through a medical situation → mitigated by deterministic red-flag rules that fire BEFORE generation
- Context staleness: acting on old injury data → mitigated by daily severity check-ins until an injury settles
- Scale honesty: everything above is proven at N=1; at N=1,000 the golden set must grow from my scenarios to a labeled corpus, rails become per-segment, and context assembly becomes per-user

## Open Questions
- Withings body composition is the LIVE admission question: the data already sits in context, but does it earn an EXPLICIT autoregulation rule? The with/without run on the golden scenarios decides. Also standing: promote the load-progression cap from prompt instruction to code
- When a second user justifies multi-tenancy
