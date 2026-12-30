"""Runs one agent with the Claude Agent SDK and returns its answer as a dict.

TICKET_PROVIDER picks a local Ollama model (default, free) or Anthropic.
"""
import asyncio
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, ResultMessage, create_sdk_mcp_server, query, tool
from claude_agent_sdk import ClaudeSDKError

HOME = Path(__file__).parent.parent.parent / "data" / "agent-home"
MODELS = {"ollama": "qwen3:8b", "anthropic": "claude-opus-5-6"}
MAX_TURNS = 8  # more than the look-up limit, so an agent always has a turn left to answer
SECONDS = 180


class AgentFailed(RuntimeError):
    """The agent gave no usable answer. A person has to handle the ticket."""


@dataclass(frozen=True)
class Tool:
    description: str
    parameters: dict
    run: Callable[..., str]


@dataclass(frozen=True)
class Job:
    role: str
    system: str
    prompt: str
    schema: dict | None  # None: a plain text answer, returned as {"summary": text}
    tools: dict[str, Tool] = field(default_factory=dict)
    # Returns why a tool call is refused, or None to allow it. It runs in code, before the tool does.
    guard: Callable[[str, dict], str | None] = lambda name, args: None
    max_calls: int = 99

    def refuse(self, name: str, args: dict, made: int) -> str | None:
        if name not in self.tools:
            return "This tool is not available."
        if made >= self.max_calls:
            return "No more look-ups for this ticket. Answer with what you have."
        return self.guard(name, args)


@dataclass
class Done:
    answer: dict
    calls: list[dict]  # what the agent asked its tools for, and what it got back
    tokens: int


def _environment() -> dict[str, str]:
    provider = os.environ.get("TICKET_PROVIDER", "ollama")
    if provider not in MODELS:
        raise ValueError(f"TICKET_PROVIDER must be one of {sorted(MODELS)}")
    key = os.environ.get("ANTHROPIC_API_KEY", "") if provider == "anthropic" else "ollama"
    # The agent inherits this process's settings. Remove any Claude login or address, so it can only use what is set here.
    for name in [name for name in os.environ if name.startswith(("CLAUDE", "ANTHROPIC"))]:
        if not (provider == "anthropic" and name == "ANTHROPIC_API_KEY"):
            del os.environ[name]
    HOME.mkdir(parents=True, exist_ok=True)
    env = {"ANTHROPIC_API_KEY": key, "CLAUDE_CONFIG_DIR": str(HOME), "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}
    if provider == "ollama":
        env |= {"ANTHROPIC_BASE_URL": os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "1500",
                # The SDK drops its own "thinking" option for a model it does not know, so set it on the request itself.
                "CLAUDE_CODE_EXTRA_BODY": '{"thinking": {"type": "disabled"}, "temperature": 0}'}
    return env


def _server(job: Job, calls: list[dict]):
    def wrap(name: str, spec: Tool):
        @tool(name, spec.description, spec.parameters)
        async def run(args):
            result = spec.run(**args)
            next(call for call in calls if call == {"tool": name, "args": args})["result"] = result
            return {"content": [{"type": "text", "text": result}]}
        return run
    return create_sdk_mcp_server("desk", tools=[wrap(name, spec) for name, spec in job.tools.items()])


async def run_agent(job: Job) -> Done:
    provider = os.environ.get("TICKET_PROVIDER", "ollama")
    calls: list[dict] = []

    async def check(event, _id, _context):
        name = event["tool_name"].removeprefix("mcp__desk__")
        if name == "StructuredOutput":  # how the SDK returns the final answer
            return {}
        reason = job.refuse(name, event["tool_input"], len(calls))
        # Written down when it is checked, so several calls at once still count in order.
        calls.append({"tool": name, "args": event["tool_input"]} | ({"refused": reason} if reason else {}))
        if not reason:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}

    options = ClaudeAgentOptions(
        model=MODELS[provider], env=_environment(), cwd=HOME,
        system_prompt=job.system,
        tools=[], mcp_servers={"desk": _server(job, calls)} if job.tools else {}, strict_mcp_config=True, setting_sources=[],
        allowed_tools=[f"mcp__desk__{name}" for name in job.tools], permission_mode="dontAsk",
        # on_failure: if the check itself crashes, refuse the call.
        hooks={"PreToolUse": [HookMatcher(hooks=[check], on_failure="block")]},
        max_turns=MAX_TURNS, max_budget_usd=0.25, output_format={"type": "json_schema", "schema": job.schema} if job.schema else None)
    result = None
    try:
        async with asyncio.timeout(SECONDS):
            async for message in query(prompt=job.prompt, options=options):
                if isinstance(message, ResultMessage):
                    result = message
    except (ClaudeSDKError, TimeoutError) as error:
        raise AgentFailed(f"{job.role} stopped: {result.subtype if result else type(error).__name__}") from error
    answer = result and (result.structured_output if job.schema else {"summary": result.result} if result.result else None)
    if not isinstance(answer, dict):
        raise AgentFailed(f"{job.role} gave no usable answer ({result.subtype if result else 'nothing came back'})")
    usage = result.usage or {}
    return Done(answer, calls, usage.get("input_tokens", 0) + usage.get("output_tokens", 0))


def as_text(data) -> str:
    return json.dumps(data, ensure_ascii=False)
