"""Agent loop: routing, token budget, context compaction, policy, arg validation/repair,
prompt-injection guard, parallel tool calls and tracing. No UI or network code in here."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from policy import Policy, validate_args, wrap_untrusted, UNTRUSTED
from providers import Cancelled, estimate_cost
from router import route as default_route, format_direct
from tracing import Tracer


class ToolBox:
    """Interface the agent needs. Implemented by main.py (real) and tests/evals (fake)."""
    def schemas(self): raise NotImplementedError
    def execute(self, name, args): raise NotImplementedError
    def confirm(self, prompt): return False


@dataclass
class AgentResult:
    reply: str
    messages: list
    trace_id: str = ""
    route: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    model_calls: int = 0
    tool_calls: list = field(default_factory=list)   # [(name, args, ok)]
    notes: list = field(default_factory=list)


def parse_args(raw):
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    v = json.loads(raw)
    if not isinstance(v, dict):
        raise ValueError("arguments must be a JSON object")
    return v


def est_tokens(messages):
    return sum(len(str(m.get("content") or "")) + len(json.dumps(m.get("tool_calls") or "")) for m in messages) // 4


def compact(messages, max_tokens, summarize=None, keep_last=6):
    """Shrink context: truncate old tool outputs first, then summarise the oldest turns."""
    if est_tokens(messages) <= max_tokens:
        return messages, False
    msgs = [dict(m) for m in messages]
    for m in msgs[1:-keep_last]:
        if m.get("role") == "tool" and len(m.get("content", "")) > 300:
            m["content"] = m["content"][:300] + " …[truncated]"
    if est_tokens(msgs) <= max_tokens or summarize is None or len(msgs) <= keep_last + 2:
        return msgs, True
    old, recent = msgs[1:-keep_last], msgs[-keep_last:]
    while recent and recent[0].get("role") == "tool":      # never start recent with an orphan tool result
        old.append(recent.pop(0))
    summary = summarize(old)
    return [msgs[0], {"role": "system", "content": "Summary of earlier conversation: " + summary}] + recent, True


class Agent:
    def __init__(self, providers, toolbox, policy=None, tracer=None, system="", max_rounds=6, token_budget=0,
                 context_tokens=6000, prices=None, router=default_route, direct_tools=None, guard=None):
        """providers: {'small': Provider, 'large': Provider}; a single provider may be passed as {'small': p}."""
        self.providers = providers
        self.toolbox, self.policy, self.tracer = toolbox, policy or Policy(), tracer or Tracer(enabled=False)
        self.system, self.max_rounds, self.token_budget = system, max_rounds, token_budget
        self.context_tokens, self.prices, self.router = context_tokens, prices or {}, router
        self.direct_tools = direct_tools or {}
        self.guard = guard         # guardrails.Guard or None
        self.orchestrator = None   # set to a PlanExecuteCritic to enable '/plan <goal>'

    def _provider(self, tier):
        return self.providers.get(tier) or self.providers.get("small") or next(iter(self.providers.values()))

    def run(self, history, user_text, cancel=None, holder=None, on_event=None):
        emit = on_event or (lambda kind, text: None)
        with self.tracer.span("turn", input=user_text) as turn_attrs:
            ctx = self.tracer.current()
            if self.guard is not None:
                user_text, why, gev = self.guard.check_input(user_text)
                for e in gev: emit("guard", f"input {e['kind']}: {e['action']} ({e['count']})")
                if why:
                    msg = f"Blocked by guardrail: {why}."
                    turn_attrs.update(route="guard:blocked", reply=msg)
                    return AgentResult(msg, [{"role": "user", "content": "[blocked]"}, {"role": "assistant", "content": msg}], ctx["trace_id"], "guard:blocked")
            r = self.router(user_text)
            turn_attrs["route"] = f"{r.kind}:{r.tool or r.tier}"
            hist = list(history)
            if self.system:                      # always run with the CURRENT system prompt (tools/servers can change between turns)
                if hist and hist[0].get("role") == "system": hist[0] = {**hist[0], "content": self.system}
                else: hist.insert(0, {"role": "system", "content": self.system})
            msgs = hist + [{"role": "user", "content": user_text}]
            res = AgentResult("", msgs, ctx["trace_id"], turn_attrs["route"])
            self.policy.tainted = False
            if r.kind == "direct" and r.tool in self.direct_tools:
                with self.tracer.span("tool_call", tool=r.tool, args=r.args, direct=True) as a:
                    out = self.direct_tools[r.tool](**r.args)
                    a["ok"] = out.get("ok", True); a["result"] = json.dumps(out, default=str)[:2000]
                res.tool_calls.append((r.tool, r.args, a["ok"]))
                res.reply = format_direct(r.tool, out)
                msgs.append({"role": "assistant", "content": res.reply})
                turn_attrs["reply"] = res.reply[:500]
                return res
            if r.kind == "plan" and self.orchestrator is not None:
                sub = self.orchestrator.run(history, r.args["goal"], cancel, holder, on_event)
                turn_attrs.update(reply=sub.reply[:500], prompt_tokens=sub.prompt_tokens, completion_tokens=sub.completion_tokens)
                sub.trace_id, sub.route = ctx["trace_id"], "plan"
                return sub
            provider = self._provider(r.tier)
            for rnd in range(self.max_rounds):
                if cancel is not None and cancel.is_set():
                    raise Cancelled("Generation cancelled.")
                if self.token_budget and res.prompt_tokens + res.completion_tokens >= self.token_budget:
                    res.reply = f"Stopped: token budget of {self.token_budget} reached."
                    break
                msgs[:], shrank = compact(msgs, self.context_tokens, lambda old: self._summarize(provider, old))
                if shrank:
                    res.notes.append("context compacted")
                def on_token(delta):
                    emit("stream_reset" if delta is None else "token", "" if delta is None else delta)
                with self.tracer.span("model_call", provider=provider.name, model=provider.model, round=rnd) as a:
                    comp = provider.chat(msgs, self.toolbox.schemas(), cancel, holder, on_token=on_token)
                    a.update(provider=comp.provider, model=comp.model, prompt_tokens=comp.prompt_tokens,
                             completion_tokens=comp.completion_tokens, latency_ms=comp.latency_ms, attempts=comp.attempts, notes=comp.notes)
                res.model_calls += 1; res.prompt_tokens += comp.prompt_tokens; res.completion_tokens += comp.completion_tokens
                res.cost_usd += estimate_cost(comp, self.prices); res.notes += comp.notes
                emit("usage", json.dumps({"prompt": res.prompt_tokens, "completion": res.completion_tokens, "cost": res.cost_usd}))
                msg = comp.message
                msgs.append(msg)
                calls = msg.get("tool_calls") or []
                if calls:
                    emit("stream_reset", "")      # pre-tool chatter is replaced by the tool timeline
                if not calls:
                    res.reply = msg.get("content") or "(No response)"
                    break
                self._run_calls(calls, msgs, res, ctx, cancel, emit)
            else:
                res.reply = "Reached the maximum tool-call rounds. Please narrow the request."
            if self.guard is not None:
                res.reply, gev = self.guard.check_output(res.reply)
                for e in gev: emit("guard", f"output {e['kind']}: {e['action']} ({e['count']})")
                if gev and msgs and msgs[-1].get("role") == "assistant": msgs[-1] = {**msgs[-1], "content": res.reply}
            turn_attrs.update(reply=res.reply[:500], prompt_tokens=res.prompt_tokens, completion_tokens=res.completion_tokens)
            return res

    def _summarize(self, provider, old):
        text = "\n".join(f"{m.get('role')}: {str(m.get('content') or '')[:400]}" for m in old)
        comp = provider.chat([{"role": "system", "content": "Summarize this conversation in under 120 words, keeping facts, names and decisions."},
                              {"role": "user", "content": text}], [], None, None)
        return comp.message.get("content", "")

    def _run_calls(self, calls, msgs, res, ctx, cancel, emit):
        schemas = {t["function"]["name"]: t["function"].get("parameters") for t in self.toolbox.schemas()}
        prepared = []
        for i, call in enumerate(calls):
            fn = call.get("function", {}); name = fn.get("name") or ""
            err, args = None, {}
            try:
                args = parse_args(fn.get("arguments"))
            except (ValueError, json.JSONDecodeError) as exc:
                err = f"Invalid JSON arguments: {exc}"
            if err is None and name not in schemas:
                err = f"Unknown tool '{name}'. Available: {', '.join(sorted(schemas))}"
            if err is None:
                errs = validate_args(schemas[name], args)
                if errs:
                    err = "Invalid arguments: " + "; ".join(errs) + f". Expected schema: {json.dumps(schemas[name])}. Fix the call and try again."
            prepared.append((i, call, name, args, err))

        def run_one(item):
            i, call, name, args, err = item
            emit("tool_start", name)
            t0 = time.time()
            with self.tracer.span("tool_call", parent=ctx, tool=name, args=args) as a:
                if err:
                    a["ok"] = False; a["error"] = err
                    emit("tool_end", json.dumps({"tool": name, "ms": 0, "ok": False}))
                    return i, {"ok": False, "error": err}
                why = self.guard.check_tool(name, args) if self.guard is not None else ""
                if why:
                    emit("guard", f"tool {name}: blocked")
                    a["ok"] = False; a["error"] = why; a["policy"] = "guard"
                    emit("tool_end", json.dumps({"tool": name, "ms": 0, "ok": False}))
                    return i, {"ok": False, "error": "Blocked by guardrail: " + why}
                decision = self.policy.decide(name)
                a["policy"] = decision
                if decision == "deny":
                    out = {"ok": False, "error": f"Tool '{name}' is blocked by policy."}
                elif decision == "ask":
                    warn = "\n\nWARNING: content read earlier in this turn looked like a prompt-injection attempt." if self.policy.tainted else ""
                    if not self.toolbox.confirm(f"Allow tool '{name}'?\n{json.dumps(args, ensure_ascii=False)[:600]}{warn}"):
                        out = {"ok": False, "cancelled": True, "error": "User declined this tool call."}
                    else:
                        out = self.toolbox.execute(name, args)
                else:
                    out = self.toolbox.execute(name, args)
                a["ok"] = bool(out.get("ok", True)); a["result"] = json.dumps(out, default=str)[:2000]
                self.policy.audit(tool=name, args=args, decision=decision, ok=a["ok"])
                emit("tool_end", json.dumps({"tool": name, "ms": int((time.time() - t0) * 1000), "ok": a["ok"]}))
                return i, out

        # side-effect tools (need a human prompt) run sequentially; the rest in parallel
        safe = [p for p in prepared if p[4] or self.policy.decide(p[2]) == "allow"]
        slow = [p for p in prepared if p not in safe]
        results = {}
        if len(safe) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(safe))) as pool:
                for i, out in pool.map(run_one, safe):
                    results[i] = out
        else:
            for p in safe:
                i, out = run_one(p); results[i] = out
        for p in slow:
            if cancel is not None and cancel.is_set():
                raise Cancelled("Generation cancelled.")
            i, out = run_one(p); results[i] = out
        for i, call, name, args, err in prepared:
            out = results[i]
            res.tool_calls.append((name, args, bool(out.get("ok", True))))
            text = json.dumps(out, ensure_ascii=False)
            if (name in UNTRUSTED or name.startswith("mcp__")) and not err:
                text, hits = wrap_untrusted(name, text)
                if hits:
                    self.policy.tainted = True
                    res.notes.append(f"possible prompt injection in output of {name}")
                    self.policy.audit(event="injection_suspected", tool=name, patterns=hits)
            m = {"role": "tool", "tool_name": name, "content": text}
            if call.get("id"):
                m["tool_call_id"] = call["id"]
            msgs.append(m)
