"""Plan -> execute -> critique loop. A planner splits the goal into steps, the normal tool-using Agent executes each,
a critic accepts or sends one retry with feedback, then a final answer is synthesised from the step results."""
import json
import re

from agent import Agent, AgentResult
from router import Route

PLANNER = ("You are a planner. Break the user's goal into at most {n} short, concrete, independently executable steps that use the available tools. "
           'Reply with ONLY JSON: {{"steps":[{{"task":"..."}}]}}. If one step is enough, return one step.')
CRITIC = ('You are a strict reviewer. Given a goal, a step and its result, decide if the step was completed correctly with real evidence '
          '(tool results), not guesses. Reply with ONLY JSON: {"ok":true|false,"feedback":"what to fix"}.')
SYNTH = "Write the final answer to the user's goal using the step results. Be concise. Mention any step that failed or could not be verified."


def extract_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group())
    except json.JSONDecodeError:
        return None


class PlanExecuteCritic:
    def __init__(self, agent: Agent, planner, critic=None, max_steps=5, max_retries=1):
        self.agent, self.planner, self.critic = agent, planner, critic or planner
        self.max_steps, self.max_retries = max_steps, max_retries
        self.inner = Agent(agent.providers, agent.toolbox, agent.policy, agent.tracer, agent.system, agent.max_rounds, agent.token_budget,
                           agent.context_tokens, agent.prices, router=lambda t: Route("llm", tier="small"), direct_tools={}, guard=getattr(agent, "guard", None))

    def _ask(self, provider, system, user, totals):
        c = provider.chat([{"role": "system", "content": system}, {"role": "user", "content": user}], [], None, None)
        totals["p"] += c.prompt_tokens; totals["c"] += c.completion_tokens; totals["calls"] += 1
        return c.message.get("content", "")

    def run(self, history, goal, cancel=None, holder=None, on_event=None):
        emit = on_event or (lambda k, t: None)
        tr = self.agent.tracer
        totals = {"p": 0, "c": 0, "calls": 0}
        res = AgentResult("", list(history) + [{"role": "user", "content": goal}])
        with tr.span("plan", goal=goal) as pa:
            ctx = tr.current(); res.trace_id = ctx["trace_id"]
            raw = self._ask(self.planner, PLANNER.format(n=self.max_steps) + "\nTools: " + ", ".join(t["function"]["name"] for t in self.agent.toolbox.schemas()), goal, totals)
            plan = extract_json(raw)
            steps = [s["task"] for s in (plan or {}).get("steps", []) if isinstance(s, dict) and s.get("task")][: self.max_steps] or [goal]
            pa["steps"] = steps
        emit("plan", " → ".join(f"{i+1}. {s}" for i, s in enumerate(steps)))
        results = []
        for i, task in enumerate(steps, 1):
            prompt_ctx = "\n".join(f"Step {j} result: {r['result'][:600]}" for j, r in enumerate(results, 1))
            feedback = ""
            for attempt in range(self.max_retries + 1):
                with tr.span("plan_step", parent=ctx, index=i, task=task, attempt=attempt) as sa:
                    sub = self.inner.run([m for m in history if m.get("role") == "system"][:1],
                                         f"Overall goal: {goal}\n{prompt_ctx}\nCurrent step {i}/{len(steps)}: {task}" + (f"\nReviewer feedback to address: {feedback}" if feedback else ""),
                                         cancel, holder, on_event)
                    res.tool_calls += sub.tool_calls; res.notes += sub.notes
                    res.prompt_tokens += sub.prompt_tokens; res.completion_tokens += sub.completion_tokens; res.model_calls += sub.model_calls; res.cost_usd += sub.cost_usd
                    verdict = extract_json(self._ask(self.critic, CRITIC, f"Goal: {goal}\nStep: {task}\nResult: {sub.reply[:1500]}\nTools used: {[t for t, _, _ in sub.tool_calls]}", totals)) or {"ok": True}
                    sa.update(ok=bool(verdict.get("ok", True)), feedback=verdict.get("feedback", ""), result=sub.reply[:500])
                if verdict.get("ok", True) or attempt >= self.max_retries:
                    results.append({"task": task, "result": sub.reply, "accepted": bool(verdict.get("ok", True))}); break
                feedback = str(verdict.get("feedback", ""))
        summary = "\n".join(f"{i}. {r['task']} -> {'OK' if r['accepted'] else 'UNVERIFIED'}: {r['result'][:800]}" for i, r in enumerate(results, 1))
        res.reply = self._ask(self.planner, SYNTH, f"Goal: {goal}\n\n{summary}", totals)
        res.prompt_tokens += totals["p"]; res.completion_tokens += totals["c"]; res.model_calls += totals["calls"]
        res.route = f"plan:{len(steps)}steps"
        res.messages.append({"role": "assistant", "content": res.reply})
        res.notes.append("plan: " + " | ".join(steps))
        return res
