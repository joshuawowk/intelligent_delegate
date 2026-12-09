# Handing a question up: `NEEDS_GUIDANCE`

Read this when a tier returns a `NEEDS_GUIDANCE` block, or when you are deciding whether a
cheap tier should be allowed to consult the session advisor. The rule is in `SKILL.md` →
"When an agent hands up a question"; this file has the reasoning, the arithmetic and the
limits. Measurements and method: `evals/facts-2026-12-09.md`.

## The problem

A session's advisor is attached to **every** subagent, and no per-agent setting removes it
(`model-selection.md` → "Two things that break the table above"). So a Sonnet `drafter`
decides for itself when to ask the advisor, and the advisor is a much pricier model that
re-reads the agent's whole transcript, with no cache reuse between calls. Measured over
ten weeks of real sessions, with a Fable advisor configured:

- 41% of Sonnet-tier agents (235 of 568) consulted it at least once;
- a consult cost about $1.30, against a Sonnet agent's own cost of about $0.50-$1.60;
- the consult bill roughly doubled `drafter`'s cost.

The advisor sees only the agent's transcript. The orchestrator sees what the agent cannot:
the conversation, the user's intent, and every earlier decision. For a question about *what
was meant*, the caller is the better-informed party as well as the cheaper one.

## The protocol

**Agent side** (`worker`, `drafter`, `inspector`, `mechanical`, `scout`; defined in
`agents/*.md`). Do not call the advisor. When a decision blocks the agent that the repo
cannot settle, it finishes everything unblocked and ends its return with:

```
NEEDS_GUIDANCE
question: <one question the caller can answer in a sentence or two>
tried: <what it read or ran to settle it, with file:line>
default: <what it will do if the caller says "your call">
```

`builder`, `reviewer` and `judge` are not changed. They run at the orchestrator's tier or
above, so a hand-up to the orchestrator buys nothing; a stronger second opinion is what
those tiers are for.

**Orchestrator side**, in order, stopping at the first that works:

1. **Answer from what you hold.** One `SendMessage` to the same agent. If its `default` is
   fine, say "use your default" and nothing more.
2. **Consult your own advisor**, then answer, only when an escalation predicate fires: an
   unstated invariant, an absence proof, security / money / deletion / migrations /
   concurrency, or two readings you cannot kill by asking or reading one target.
3. **No advisor configured and still undecided:** take the `default`; ask the user first if
   the choice is destructive.

Always `SendMessage` the agent that asked. It resumes with its history intact; a fresh
`Agent` call pays a cold start and loses everything it read (anti-pattern 2).

**One hand-up per agent.** A second `NEEDS_GUIDANCE` from the same agent means the task is
the wrong tier for it. Re-route it to `builder` (writes) or `reviewer` (read-only) rather
than answering a third time; each round trip costs a wake-up.

**Not a wrong-tier return.** "This task needs a higher tier because X" is a different
return, already in the tier definitions, and the caller re-routes it. `NEEDS_GUIDANCE` is
for one answerable question on a task that is otherwise the right shape.

## What a hand-up costs

List prices, measured 2026-09-30 to 2026-12-08 from the transcripts (`facts-2026-12-09.md`):

| path | cost per question |
|---|--:|
| Sonnet tier consults the advisor directly (today) | $1.30 mean |
| Hand-up, answered by the orchestrator from its own context | about $0.35 |
| Hand-up, then the orchestrator consults the advisor | about $2.74 |

The $0.35 is two orchestrator requests (about $0.12 each at a ~316K-token context, the
measured wake-up cost) plus the resume: $0.03 when the agent's cache is warm, $0.48 when
more than five minutes have passed. Resumes here were 81% warm, mean $0.11.

The last row is dearer than the direct consult because the advisor reads the *orchestrator's*
context (median 171K tokens) rather than the agent's (median 86K). So the chain saves money
only while the orchestrator escalates a minority:

```
break-even share p* = (direct − handup) / advisor-from-orchestrator = (1.30 − 0.35) / 2.39 ≈ 0.40
```

Escalate fewer than about four hand-ups in ten and it is cheaper than today; escalate every
one and it costs about twice as much. That is why step 2 is gated on a predicate rather
than on a feeling. The break-even moves with your context size: re-derive it with
`scripts/delegation_audit.py` after a long session, where the orchestrator's context, and so
the advisor's read of it, is larger.

Two effects are not in the table, both in its favour: a hand-up replaces only the consults
that were *decisions*, and many consults are "check this before I finish", which the new
rule removes entirely instead of rerouting; and the hand-up is only paid when the agent
really is stuck.

## Inside a Workflow

A Workflow stage cannot ask: nothing is listening while the script runs. A stage with a
`schema` has no channel for the block either, so the tiers take their stated `default` and
flag it as a default in their return. Give the stage's schema a `defaults_taken` field (an
array of strings) and read it when the Workflow returns. A default taken on a decision that
fires an escalation predicate is a reason to re-run that one item on `builder` or
`reviewer`, not to accept it.

## What this does not do

- **It is not shown to reduce consults.** `evals/probe_consult.py` showed the block is
  produced when a task is blocked, withheld when it is not, and answerable by `SendMessage`.
  On a blocked brief the old text also stopped and asked, in prose, without consulting: the
  rule changed the form of the stop, not whether it happened. A consult is about 2 per 100
  requests, so a short probe cannot show it fall; real sessions can.
- **It does not remove the advisor.** The advisor is attached server-side and no definition,
  hook or permission rule reaches it. This is a prompt rule, and a model can ignore it.
  Check it: `scripts/delegation_audit.py` itemises every consult per agent and flags a
  Sonnet or Haiku tier that made one. `evals/facts-2026-12-09.md` holds the baseline.
- **It does not make the orchestrator's answer better than the advisor's** on a question
  about the code. It is better informed about intent and worse placed on a deep technical
  one, which it has not read. The `tried` line exists to give it enough to decide or to
  recognise that it should escalate.
- **It does not help a session with no `SendMessage`.** Resuming a finished agent needs it.
  Where it is unavailable, the `default` is the only answer.

If Claude Code gains a per-agent advisor setting (several open requests ask for one),
replace the prompt rule with it: set the Sonnet and Haiku tiers to no advisor and keep
this file for the hand-up protocol alone.
