"""Test doubles shared by unit tests, evals and replay (no network)."""
import json
from providers import Completion, Provider, Cancelled
from agent import ToolBox

SCHEMAS = [
    {"type": "function", "function": {"name": n, "description": n, "parameters": p}} for n, p in [
        ("list_files", {"type": "object", "properties": {"directory": {"type": "string"}}}),
        ("read_email", {"type": "object", "properties": {"message_id": {"type": "string"}}, "required": ["message_id"]}),
        ("list_emails", {"type": "object", "properties": {"query": {"type": "string"}}}),
        ("create_gmail_draft", {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}, "required": ["to", "subject", "body"]}),
        ("translate_text", {"type": "object", "properties": {"text": {"type": "string"}, "target_language": {"type": "string"}}, "required": ["text", "target_language"]}),
        ("search_news", {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}),
        ("remember", {"type": "object", "properties": {"category": {"type": "string"}, "text": {"type": "string"}}, "required": ["category", "text"]}),
        ("search_documents", {"type": "object", "properties": {"query": {"type": "string"}, "k": {"type": "integer"}}, "required": ["query"]}),
        ("run_python", {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}),
        ("mcp__verifier__verify_math", {"type": "object", "properties": {"expression": {"type": "string"}, "claimed_result": {"type": "string"}}, "required": ["expression"]}),
        ("get_weather", {"type": "object", "properties": {"location": {"type": "string"}}, "required": ["location"]}),
    ]]


class FakeToolBox(ToolBox):
    """Deterministic tools with canned outputs; records calls. `outputs` overrides per tool."""
    def __init__(self, outputs=None, approve=True, schemas=None):
        self.outputs, self.approve, self._schemas = outputs or {}, approve, schemas or SCHEMAS
        self.calls, self.confirms = [], []

    def schemas(self): return self._schemas

    def execute(self, name, args):
        self.calls.append((name, args))
        out = self.outputs.get(name, {"ok": True, "result": f"{name} ok"})
        return out(args) if callable(out) else out

    def confirm(self, prompt):
        self.confirms.append(prompt); return self.approve


class ScriptedProvider(Provider):
    """Replays a list of assistant messages; `script` items are dicts or callables(messages)->dict."""
    name, model = "scripted", "scripted-1"

    def __init__(self, script, tokens=(10, 5)):
        self.script, self.i, self.tokens, self.seen = list(script), 0, tokens, []

    def chat(self, messages, tools, cancel_event=None, holder=None, on_token=None):
        if cancel_event is not None and cancel_event.is_set(): raise Cancelled("Generation cancelled.")
        self.seen.append(list(messages))
        item = self.script[min(self.i, len(self.script) - 1)]; self.i += 1
        msg = item(messages) if callable(item) else item
        if on_token:
            text = msg.get("content", "")
            for k in range(0, len(text), 4): on_token(text[k:k + 4])
        return Completion({"role": "assistant", "content": msg.get("content", ""), "tool_calls": msg.get("tool_calls", [])},
                          self.name, self.model, *self.tokens, latency_ms=1)


def call(name, args, id=None):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": json.dumps(args) if not isinstance(args, str) else args}}
