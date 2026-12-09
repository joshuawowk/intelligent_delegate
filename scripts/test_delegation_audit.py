#!/usr/bin/env python3
"""Tests for delegation_audit.py. Run: python3 scripts/test_delegation_audit.py

Builds a small synthetic transcript in a temp dir — an Opus orchestrator, two Sonnet
subagents (one tiered, one untiered), two background notifications and one cache
rebuild — and checks the arithmetic and the findings against hand-computed values. The
tiered worker makes one Fable 5.2 advisor consult and hands a question up; a second
transcript has a worker that does neither, and a third a worker that only hands up.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import delegation_audit as da  # noqa: E402


def usage(inp=0, w5=0, w1=0, read=0, out=0):
    return {"input_tokens": inp, "cache_creation_input_tokens": w5 + w1,
            "cache_creation": {"ephemeral_5m_input_tokens": w5, "ephemeral_1h_input_tokens": w1},
            "cache_read_input_tokens": read, "output_tokens": out}


def consult(model="claude-fable-5-2", inp=50_000, out=2_000):
    """One usage.iterations[] entry the way the API reports an advisor consult."""
    return {"type": "advisor_message", "model": model, "input_tokens": inp, "output_tokens": out,
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


def asst(mid, model, u, t, effort="xhigh", content=None, advisor=None, iterations=None):
    if iterations:
        u = dict(u, iterations=[{"type": "message", "input_tokens": 1, "output_tokens": 1}] + iterations)
    r = {"type": "assistant", "timestamp": t, "effort": effort,
         "message": {"id": mid, "model": model, "usage": u, "content": content or [{"type": "text", "text": "x"}]}}
    if advisor:
        r["advisorModel"] = advisor
    return r


def build(tmp):
    main = os.path.join(tmp, "sess.jsonl")
    sub_dir = os.path.join(tmp, "sess", "subagents")
    os.makedirs(sub_dir)
    O, S = "claude-opus-5-5", "claude-sonnet-5-5"
    rows = [
        asst("m1", O, usage(inp=10, w1=200_000, out=1_000), "2026-10-22T00:00:00Z",
             content=[{"type": "tool_use", "name": "Agent", "id": "t1", "input": {"subagent_type": "intelligent-delegate:worker"}}]),
        # the same API response again, as a second content block: must not double count
        asst("m1", O, usage(inp=10, w1=200_000, out=1_000), "2026-10-22T00:00:01Z",
             content=[{"type": "tool_use", "name": "Agent", "id": "t2", "input": {}}]),
        {"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-10-22T00:05:00Z",
         "content": "<agent-message from=\"a\">hand-back</agent-message>"},
        {"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-10-22T00:05:00Z",
         "content": "<task-notification><task-id>a</task-id></task-notification>"},
        {"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-10-22T00:06:00Z",
         "content": "<task-notification><task-id>b</task-id></task-notification>"},
        asst("m2", O, usage(inp=5, read=200_000, w1=1_000, out=500), "2026-10-22T00:05:01Z"),
        # a rebuild: >half the prompt written again
        asst("m3", O, usage(inp=5, w5=150_000, read=60_000, out=500), "2026-10-22T00:10:00Z"),
    ]
    with open(main, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    for aid, meta, eff in (("a", {"agentType": "intelligent-delegate:worker", "description": "tiered", "requestShape": "background"}, "medium"),
                           ("b", {"agentType": "general-purpose", "description": "untiered"}, "xhigh")):
        with open(os.path.join(sub_dir, "agent-%s.jsonl" % aid), "w") as fh:
            fh.write(json.dumps(asst("s%s1" % aid, S, usage(inp=3, w5=10_000, out=2_000), "2026-10-22T00:01:00Z", effort=eff, advisor=O)) + "\n")
            extra = {}
            if aid == "a":      # the tiered worker consults the advisor once, then hands a question up
                extra = {"iterations": [consult()],
                         "content": [{"type": "text", "text": "Did the rest.\n\nNEEDS_GUIDANCE\nquestion: which one?\ndefault: A"}]}
            fh.write(json.dumps(asst("s%s2" % aid, S, usage(inp=3, read=10_000, out=1_000), "2026-10-22T00:02:00Z", effort=eff, advisor=O, **extra)) + "\n")
        with open(os.path.join(sub_dir, "agent-%s.meta.json" % aid), "w") as fh:
            json.dump(meta, fh)
    return main


def close(a, b, tol=1e-6):
    return abs(a - b) <= tol


def main():
    fails = []
    with tempfile.TemporaryDirectory() as tmp:
        path = build(tmp)
        m, subs = da.load(path)
        a = da.analyse(m, subs)
        o = a["orchestrator"]

        # Opus 5.5: in 4, w5 5, w1h 8, read 0.20, out 20 ($/MTok)
        m1 = (10 * 4 + 200_000 * 8 + 1_000 * 20) / 1e6
        m2 = (5 * 4 + 200_000 * 0.20 + 1_000 * 8 + 500 * 20) / 1e6
        m3 = (5 * 4 + 150_000 * 5 + 60_000 * 0.20 + 500 * 20) / 1e6
        # Sonnet 5.5: in 2, w5 2.5, read 0.10, out 10
        sub = ((3 * 2 + 10_000 * 2.5 + 2_000 * 10) + (3 * 2 + 10_000 * 0.10 + 1_000 * 10)) / 1e6
        # Fable 5.2: in 8, out 40 ($/MTok). One consult of 50K in, 2K out.
        adv = (50_000 * 8 + 2_000 * 40) / 1e6
        row = {r["agentType"]: r for r in a["subagents"]}
        checks = [
            ("orchestrator requests dedupe by message id", o["requests"] == 3),
            ("orchestrator cost", close(o["cost"], round(m1 + m2 + m3, 4))),
            ("subagent model cost each, consult not in the top-level usage", all(close(r["cost"], round(sub, 4)) for r in a["subagents"])),
            ("total includes the consult", close(a["estimated_total_usd"], round(m1 + m2 + m3 + 2 * sub + adv, 4))),
            ("one consult itemised", a["advisor"]["consults"] == 1),
            ("consult priced at Fable 5.2 rates, not the agent's", close(a["advisor"]["cost"], round(adv, 4))),
            ("consult lands on the worker, not the general-purpose agent",
             row["intelligent-delegate:worker"]["consults"] == 1 and row["general-purpose"]["consults"] == 0),
            ("worker advisor cost", close(row["intelligent-delegate:worker"]["advisor_cost"], round(adv, 4))),
            ("one NEEDS_GUIDANCE hand-up counted", row["intelligent-delegate:worker"]["handups"] == 1),
            ("orchestrator made no consult", o["consults"] == 0),
            ("notifications count task-notifications only", o["notifications"] == 2),
            ("one cache rebuild", o["cache_rebuilds"] == 1),
            ("both Agent tool_use blocks counted", o["agent_calls"] == 2),
            ("session model and effort", a["session_model"] == "claude-opus-5-5" and a["session_effort"] == "xhigh"),
        ]
        codes = {f["code"] for f in a["findings"]}
        for code in ("orchestrator-heavy", "large-orchestrator-context", "notification-wakeups",
                     "cache-rebuilds", "untiered-subagents", "inherited-effort", "advisor-above-tier",
                     "advisor-consults", "subagent-consulted-advisor"):
            checks.append(("finding " + code, code in codes))
        checks.append(("no session-model-fanout finding: no subagent ran Opus", "session-model-fanout" not in codes))

        # Haiku 5.5 bills 5x on a request whose prompt passes 100K, cache tokens included
        hu = usage(inp=1_000, read=100_000, out=100)
        expect = 5 * (1_000 * 0.10 + 100_000 * 0.01 + 100 * 0.50) / 1e6
        checks.append(("Haiku long-prompt multiplier", close(da.cost_of("claude-haiku-5-5", hu), expect)))
        fu = dict(usage(inp=0, read=1_000_000, out=0), speed="fast")
        checks.append(("fast mode doubles Opus 5.5 cache reads", close(da.cost_of("claude-opus-5-5", fu), 0.40)))
        checks.append(("unknown model prices as None", da.cost_of("some-other-model", hu) is None))
        checks.append(("[1m] suffix is canonicalised", da.canonical("claude-opus-5-5[1m]") == "claude-opus-5-5"))

        S = "claude-sonnet-5-5"
        # One API response streamed over two records: the first carries a provisional output_tokens
        # and no consult, the last the final count and the consult. The last record must win.
        stream = os.path.join(tmp, "stream")
        os.makedirs(os.path.join(stream, "sess", "subagents"))
        with open(os.path.join(stream, "sess.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("z0", "claude-opus-5-5", usage(inp=1, read=1_000, out=10), "2026-10-22T00:00:00Z")) + "\n")
        with open(os.path.join(stream, "sess", "subagents", "agent-w.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("zw1", S, usage(inp=1, w5=500, out=5), "2026-10-22T00:00:30Z", effort="medium",
                                     content=[{"type": "thinking", "thinking": "..."}])) + "\n")
            fh.write(json.dumps(asst("zw1", S, usage(inp=1, w5=500, out=818), "2026-10-22T00:00:40Z", effort="medium",
                                     iterations=[consult()],
                                     content=[{"type": "tool_use", "name": "Bash", "id": "z", "input": {}}])) + "\n")
        with open(os.path.join(stream, "sess", "subagents", "agent-w.meta.json"), "w") as fh:
            json.dump({"agentType": "intelligent-delegate:worker"}, fh)
        zm, zs = da.load(os.path.join(stream, "sess.jsonl"))
        za = da.analyse(zm, zs)
        zrow = za["subagents"][0]
        checks.append(("streamed message: the last record's output_tokens counts", zrow["output"] == 818))
        checks.append(("streamed message: a consult on the last record is found", zrow["consults"] == 1))
        checks.append(("streamed message: still one request", zrow["requests"] == 1))
        checks.append(("streamed message: wall time still starts at the first record", zrow["wall_s"] == 10.0))

        # A worker that neither consults nor hands up: neither finding may fire.
        quiet = os.path.join(tmp, "quiet")
        os.makedirs(os.path.join(quiet, "sess", "subagents"))
        with open(os.path.join(quiet, "sess.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("q1", "claude-opus-5-5", usage(inp=1, read=1_000, out=10), "2026-10-22T00:00:00Z")) + "\n")
        with open(os.path.join(quiet, "sess", "subagents", "agent-w.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("qw1", S, usage(inp=1, w5=500, out=50), "2026-10-22T00:00:30Z", effort="medium")) + "\n")
        with open(os.path.join(quiet, "sess", "subagents", "agent-w.meta.json"), "w") as fh:
            json.dump({"agentType": "intelligent-delegate:worker"}, fh)
        qm, qs = da.load(os.path.join(quiet, "sess.jsonl"))
        qa = da.analyse(qm, qs)
        qcodes = {f["code"] for f in qa["findings"]}
        checks.append(("a quiet worker raises no consult or hand-up finding",
                       not qcodes & {"advisor-consults", "subagent-consulted-advisor", "handups"}))
        checks.append(("no consults means advisor cost 0", qa["advisor"]["consults"] == 0 and qa["advisor"]["cost"] == 0))

        # A worker that hands up without consulting: the good outcome, reported as such.
        hand = os.path.join(tmp, "hand")
        os.makedirs(os.path.join(hand, "sess", "subagents"))
        with open(os.path.join(hand, "sess.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("h1", "claude-opus-5-5", usage(inp=1, read=1_000, out=10), "2026-10-22T00:00:00Z")) + "\n")
        with open(os.path.join(hand, "sess", "subagents", "agent-w.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("hw1", S, usage(inp=1, w5=500, out=50), "2026-10-22T00:00:30Z", effort="medium",
                                     content=[{"type": "text", "text": "NEEDS_GUIDANCE\nquestion: q\ndefault: d"}])) + "\n")
        with open(os.path.join(hand, "sess", "subagents", "agent-w.meta.json"), "w") as fh:
            json.dump({"agentType": "intelligent-delegate:drafter"}, fh)
        hm, hs = da.load(os.path.join(hand, "sess.jsonl"))
        hcodes = {f["code"] for f in da.analyse(hm, hs)["findings"]}
        checks.append(("a hand-up with no consult is reported as a hand-up", "handups" in hcodes and "subagent-consulted-advisor" not in hcodes))

        # A builder (inherit tier) may consult: the hand-up rule does not apply to it.
        bld = os.path.join(tmp, "bld")
        os.makedirs(os.path.join(bld, "sess", "subagents"))
        with open(os.path.join(bld, "sess.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("b0", "claude-opus-5-5", usage(inp=1, read=1_000, out=10), "2026-10-22T00:00:00Z")) + "\n")
        with open(os.path.join(bld, "sess", "subagents", "agent-w.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("bw1", "claude-opus-5-5", usage(inp=1, w5=500, out=50), "2026-10-22T00:00:30Z", iterations=[consult()])) + "\n")
        with open(os.path.join(bld, "sess", "subagents", "agent-w.meta.json"), "w") as fh:
            json.dump({"agentType": "intelligent-delegate:builder"}, fh)
        bm, bs = da.load(os.path.join(bld, "sess.jsonl"))
        bcodes = {f["code"] for f in da.analyse(bm, bs)["findings"]}
        checks.append(("a builder's consult is counted but is not a rule breach",
                       "advisor-consults" in bcodes and "subagent-consulted-advisor" not in bcodes))

        # An advisor model with no price: the consult is counted, not priced at a guess, and nothing raises.
        mys = os.path.join(tmp, "mys")
        os.makedirs(os.path.join(mys, "sess", "subagents"))
        with open(os.path.join(mys, "sess.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("y0", "claude-opus-5-5", usage(inp=1, read=1_000, out=10), "2026-10-22T00:00:00Z",
                                     iterations=[consult(model="claude-mystery-9")])) + "\n")
        ym, ys = da.load(os.path.join(mys, "sess.jsonl"))
        ya = da.analyse(ym, ys)
        checks.append(("an unpriced advisor model is counted and priced at zero", ya["advisor"]["consults"] == 1 and ya["advisor"]["cost"] == 0))

        # A model missing from PRICES must be reported, not silently priced at $0.
        with open(os.path.join(tmp, "odd.jsonl"), "w") as fh:
            fh.write(json.dumps(asst("x1", "claude-mystery-9", usage(out=1_000_000), "2026-10-22T00:00:01")) + "\n")
            fh.write(json.dumps({"type": "user", "timestamp": "2026-10-22T00:00:09Z"}) + "\n")
        om, osubs = da.load(os.path.join(tmp, "odd.jsonl"))   # naive + aware timestamps: must not raise
        oa = da.analyse(om, osubs)
        checks.append(("unpriced model raises a finding", any(f["code"] == "unpriced-model" for f in oa["findings"])))
        checks.append(("unpriced model renders n/a, not $0.00", "n/a" in da.render("odd.jsonl", oa).split("\n")[4]))
        checks.append(("bare timestamp read as UTC", om.wall_s == 8.0))

        text = da.render(path, a)
        checks.append(("render mentions every finding", all("[%s]" % c in text for c in codes)))

        for name, ok in checks:
            print("  %s  %s" % ("ok  " if ok else "FAIL", name))
            if not ok:
                fails.append(name)
    print("\n%d/%d passed" % (len(checks) - len(fails), len(checks)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
