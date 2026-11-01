"""LLM transports. Each takes (system, user, json_schema) and returns the reply text.

Kept behind one small callable type so the desk can be tested with fakes and the
model behind any role can be swapped from config.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
import uuid
from typing import Callable

import httpx

log = logging.getLogger(__name__)

Transport = Callable[[str, str, dict], str]

# Length/count constraints are enforced by pydantic after the reply arrives; strip
# them from the schema sent to the API so it stays within the supported subset.
_UNSUPPORTED = {"maxLength", "minLength", "maxItems", "minItems"}


def api_schema(schema: dict | list) -> dict | list:
    if isinstance(schema, dict):
        return {k: api_schema(v) for k, v in schema.items() if k not in _UNSUPPORTED}
    if isinstance(schema, list):
        return [api_schema(v) for v in schema]
    return schema


REASONING_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "ultra", "max"}


class ChatCompletionsTransport:
    """Any OpenAI-compatible chat-completions endpoint (OpenCode Go gateway, DeepSeek direct).

    Asks for JSON mode; if the gateway rejects `response_format`, retries once without
    it (the schema is in the prompt and the validator still checks the reply).
    """

    def __init__(self, base_url: str, api_key: str, model: str, reasoning_effort: str | None = None,
                 timeout: float = 60.0):
        # OpenCode CLI ids carry a provider prefix ("opencode-go/deepseek-v4.1-flash"); the API wants the bare id.
        self.model = model.split("/", 1)[1] if model.startswith("opencode-go/") else model
        if reasoning_effort is not None and reasoning_effort not in REASONING_EFFORTS:
            raise ValueError(f"reasoning_effort {reasoning_effort!r} not in {sorted(REASONING_EFFORTS)}")
        self.reasoning_effort = reasoning_effort
        self._json_mode = True
        self._local = threading.local()      # the calling thread's last token usage (calls run in parallel)
        # OpenCode Go rejects calls without a session id (400 MissingSessionID) and routes each
        # session to its prompt cache, so every seat gets its own: see session().
        self._run_id = uuid.uuid4().hex[:12]
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout,
                                  headers={"Authorization": f"Bearer {api_key}"})

    def with_timeout(self, seconds: float) -> "Transport":
        """The same model and connection with its own per-call timeout (the strategist's replies
        are the desk's longest and need more time than a specialist's)."""
        def call(system: str, user: str, schema: dict) -> str:
            return self(system, user, schema, timeout=seconds)
        call.usage = self.usage
        return call

    def session(self, system: str) -> str:
        """One stable session id per seat for this run. Each seat's system prompt is fixed for the
        day and differs from every other seat's, so it names the seat's conversation."""
        return f"{self._run_id}-{hashlib.sha256(system.encode()).hexdigest()[:12]}"

    def __call__(self, system: str, user: str, schema: dict, timeout: float | None = None) -> str:
        body: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": f"{system}\n\nReply with JSON matching this schema:\n{json.dumps(schema)}"},
                {"role": "user", "content": user},
            ],
        }
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        if self._json_mode:
            body["response_format"] = {"type": "json_object"}
        resp = self._http.post("/chat/completions", json=body, headers={"x-opencode-session": self.session(system)},
                               **({"timeout": timeout} if timeout else {}))
        if resp.status_code == 400 and self._json_mode and "response_format" in resp.text:
            self._json_mode = False
            return self(system, user, schema, timeout)
        if resp.status_code == 400 and self.reasoning_effort and "reasoning_effort" in resp.text:
            log.warning("gateway rejected reasoning_effort=%s; continuing without it", self.reasoning_effort)
            self.reasoning_effort = None
            return self(system, user, schema, timeout)
        resp.raise_for_status()
        data = resp.json()
        self._local.usage = data.get("usage")
        return _strip_fences(data["choices"][0]["message"]["content"])

    def usage(self) -> dict | None:
        """Token usage the gateway reported for this thread's last call, if any."""
        return getattr(self._local, "usage", None)


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    return t.strip()


def analyst_transport_from_env() -> Transport:
    """Analyst model from .env: DESK_LLM_BACKEND, DESK_MODEL, DESK_REASONING_EFFORT, LLM_BASE_URL.

    backend 'opencode' (default) uses OPENCODE_GO_API_KEY against LLM_BASE_URL;
    backend 'deepseek' uses DEEPSEEK_API_KEY against https://api.deepseek.com.
    """
    from desk.config import load_dotenv

    load_dotenv()
    backend = os.environ.get("DESK_LLM_BACKEND", "opencode").lower()
    if backend == "http":  # alias used in Sidhant's .env
        backend = "opencode"
    model = os.environ.get("DESK_MODEL")
    effort = os.environ.get("DESK_REASONING_EFFORT", "high")
    if not model:
        raise RuntimeError("Set DESK_MODEL (the DeepSeek v4.1 Flash model id your gateway uses)")
    if backend == "opencode":
        base = os.environ.get("LLM_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
        key = os.environ.get("OPENCODE_GO_API_KEY")
    elif backend == "deepseek":
        base, key = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com"), os.environ.get("DEEPSEEK_API_KEY")
    else:
        raise RuntimeError(f"Unknown DESK_LLM_BACKEND {backend!r} (use opencode or deepseek)")
    if not base or not key:
        raise RuntimeError(f"Missing base URL or API key for backend {backend!r}")
    # One budget per call and no retry storm: a 60 s timeout once took out all six analysts at once.
    return ChatCompletionsTransport(base, key, model, effort, timeout=float(os.environ.get("DESK_ANALYST_TIMEOUT_S", "90")))


class ClaudeCodeTransport:
    """Head trader via headless Claude Code (`claude -p`) on the user's Claude subscription.

    Tools are disabled and no session is persisted: each cycle is one self-contained
    decision. The packet goes in on stdin; --json-schema constrains the reply.
    """

    def __init__(self, model: str = "claude-opus-5-5", effort: str = "high", timeout_s: float = 300.0,
                 executable: str | None = None, run: Callable = subprocess.run):
        exe = executable or shutil.which("claude")
        if not exe:
            raise RuntimeError("Claude Code CLI ('claude') not found on PATH")
        self.exe, self.model, self.effort, self.timeout_s, self._run = exe, model, effort, timeout_s, run

    def __call__(self, system: str, user: str, schema: dict) -> str:
        cmd = [self.exe, "-p", "--output-format", "json", "--json-schema", json.dumps(api_schema(schema)),
               "--model", self.model, "--effort", self.effort, "--tools", "",
               "--system-prompt", system, "--no-session-persistence"]
        proc = self._run(cmd, input=user, capture_output=True, text=True, timeout=self.timeout_s,
                         encoding="utf-8")
        if proc.returncode != 0:
            raise RuntimeError(f"claude -p exited {proc.returncode}: {proc.stderr.strip()[:500]}")
        out = json.loads(proc.stdout)
        if out.get("is_error"):
            raise RuntimeError(f"claude -p error: {str(out.get('result'))[:500]}")
        structured = out.get("structured_output")
        return json.dumps(structured) if structured is not None else _strip_fences(out["result"])


def trader_transport_from_env() -> Transport:
    """DESK_TRADER_BACKEND:
    interactive (default) - your open Claude Code session decides via /desk-round
    claude_code           - headless `claude -p` per round
    anthropic_api         - Anthropic API (needs ANTHROPIC_API_KEY)
    """
    backend = os.environ.get("DESK_TRADER_BACKEND", "interactive").lower()
    model = os.environ.get("DESK_TRADER_MODEL", "claude-opus-5-5")
    effort = os.environ.get("DESK_TRADER_EFFORT", "high")
    if backend == "interactive":
        from desk.agents.handoff import InteractiveTraderTransport

        return InteractiveTraderTransport(deadline_s=float(os.environ.get("DESK_TRADER_DEADLINE_S", "300")))
    if backend == "deepseek":  # same gateway and model as the analysts
        return analyst_transport_from_env()
    if backend == "claude_code":
        return ClaudeCodeTransport(model, effort)
    if backend == "anthropic_api":
        return ClaudeTransport(model, effort)
    raise RuntimeError(f"Unknown DESK_TRADER_BACKEND {backend!r}")


class ClaudeTransport:
    """Claude via the Anthropic API (optional; needs ANTHROPIC_API_KEY and the anthropic package)."""

    def __init__(self, model: str = "claude-opus-5-5", effort: str = "high"):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort

    def __call__(self, system: str, user: str, schema: dict) -> str:
        resp = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": api_schema(schema)}},
            # On a safety decline the API re-runs the request on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError(f"head trader request refused: {resp.stop_details}")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("head trader reply truncated")
        return next(b.text for b in resp.content if b.type == "text")
