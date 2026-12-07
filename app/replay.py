"""Replay a recorded trace against another model, serving tool results from the recording
(deterministic, no side effects), then diff tool sequence and answer."""
import argparse
import json
import sys

from agent import Agent, ToolBox
from policy import Policy
from tracing import load_traces, Tracer


class ReplayToolBox(ToolBox):
    def __init__(self, recorded):
        self.recorded = recorded            # [(tool, args, result_json)]
        self.used, self.calls = set(), []

    def schemas(self):
        return [{"type": "function", "function": {"name": n, "description": "recorded tool", "parameters": {"type": "object"}}}
                for n in sorted({t for t, _, _ in self.recorded})]

    def execute(self, name, args):
        self.calls.append((name, args))
        for i, (t, a, r) in enumerate(self.recorded):
            if i not in self.used and t == name and a == args:
                self.used.add(i); return json.loads(r)
        for i, (t, _a, r) in enumerate(self.recorded):          # same tool, different args: reuse by order
            if i not in self.used and t == name:
                self.used.add(i); return json.loads(r)
        return {"ok": False, "error": "No recorded result for this call in the original trace."}


def extract(spans):
    root = next(s for s in spans if s["parent_id"] is None)
    tools = [s for s in spans if s["name"] == "tool_call"]
    return {"input": root["attrs"].get("input", ""), "reply": root["attrs"].get("reply", ""), "route": root["attrs"].get("route", ""),
            "tools": [(s["attrs"]["tool"], s["attrs"].get("args", {}), s["attrs"].get("result", "{}")) for s in tools if not s["attrs"].get("direct")]}


def replay(spans, provider, max_rounds=6):
    rec = extract(spans)
    tb = ReplayToolBox(rec["tools"])
    policy = Policy({n: "allow" for n, _, _ in rec["tools"]})
    agent = Agent({"small": provider}, tb, policy, Tracer(enabled=False), max_rounds=max_rounds, router=lambda t: __import__("router").Route("llm"))
    res = agent.run([], rec["input"])
    orig = [t for t, _, _ in rec["tools"]]
    new = [t for t, _, _ in res.tool_calls]
    return {"input": rec["input"], "original_tools": orig, "new_tools": new, "same_tool_sequence": orig == new,
            "original_reply": rec["reply"], "new_reply": res.reply, "tokens": res.prompt_tokens + res.completion_tokens}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("trace_id"); ap.add_argument("--provider", default="ollama"); ap.add_argument("--model")
    a = ap.parse_args()
    import main as harness
    traces = load_traces()
    if a.trace_id not in traces:
        sys.exit("Unknown trace id. Known: " + ", ".join(list(traces)[-5:]))
    print(json.dumps(replay(traces[a.trace_id], harness.make_provider(a.provider, a.model)), indent=2, ensure_ascii=False))
