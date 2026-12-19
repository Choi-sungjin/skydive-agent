"""Optional inference clients. Helium desktop jobs also use approved MP4 input via ACP."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from time import monotonic
from tempfile import TemporaryDirectory
from urllib.request import ProxyHandler, Request, build_opener

from .commands import plan, valid_text
from .ipc import _unique_object

AGENTS = {
    "local": "로컬 명령",
    "codex": "Codex",
    "claude-personal": "Claude 개인",
    "claude-team": "Claude 팀",
    "gemini-helium-xhigh": "Gemini Helium XHigh",
    "gemini-helium-xhigh-2": "Gemini Helium XHigh 2",
    "gemini-first": "Antigravity 1",
    "gemini-second": "Antigravity 2",
    "grok": "Grok",
    "ollama": "Ollama",
}
OPTIONS = """You translate a user request into one local desktop plan. Never use tools, read files, or perform actions yourself.
Output ONLY a single JSON object. No markdown. Examples of the exact schema:
{"app":"calculator","action":"calculate","text":"12+4"}
{"app":"editor","action":"new","text":"hello"}
{"app":"browser","action":"open","text":"https://example.com"}
{"app":"browser","action":"open"}
{"app":"finder","action":"inspect"}
Apps: calculator, editor, finder, safari, chrome, vscode, freecad, bambu, preview, notes, pages, keynote, numbers.
Native actions: open, focus, hide, status, inspect. No text except for calculator calculate (2 integers joined by a single + - * / with no spaces) and editor new.
Separate app browser supports open (optional public HTTPS text), inspect, back, close.
If asked a question rather than an action, or if unsupported, respond with {"answer":"short Korean answer"}. No extra fields.
Request: """


def profile_root():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "atlas-map"


def command(name):
    env = dict(os.environ)
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
              "XAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
              "AGY_LLM_GATEWAY_API_KEY", "AGY_LLM_GATEWAY_URL", "ANTIGRAVITY_LS_ADDRESS"):
        env.pop(k, None)
    if name == "codex":
        argv = ["codex", "exec", "--ignore-user-config", "--ephemeral", "--color", "never",
                "-c", "project_doc_max_bytes=0", "--skip-git-repo-check", "--sandbox", "read-only", "-"]
    elif name in ("claude-personal", "claude-team"):
        profile = profile_root() / name
        if profile.is_dir():
            env["CLAUDE_CONFIG_DIR"] = str(profile)
        elif name == "claude-team":
            raise ValueError("profile_missing")
        argv = ["claude", "-p", "--tools", "", "--no-session-persistence", "--strict-mcp-config",
                "--output-format", "text"]
    elif name in ("gemini-first", "gemini-second", "gemini-helium-xhigh", "gemini-helium-xhigh-2"):
        slot = {"gemini-helium-xhigh": "gemini-first", "gemini-helium-xhigh-2": "gemini-second"}.get(name, name)
        profile = profile_root() / slot
        if not profile.is_dir():
            raise ValueError("profile_missing")
        env.update(AGY_ADC_AUTH="false", AGY_CLI_FORCE_FILE_TOKEN_STORAGE="true")
        argv = [sys.executable, "-I", str(Path(__file__).with_name("acp.py").resolve()), str(profile)]
        if name.startswith("gemini-helium"):
            argv.append("gemini-helium-xhigh")
    elif name == "grok":
        argv = ["grok", "--tools", "", "--no-subagents", "--no-memory", "--disable-web-search", "-p"]
    else:
        raise ValueError("unknown_provider")
    return argv, env


def run_cli(name, prompt, *, stopped=None):
    argv, env = command(name)
    with TemporaryDirectory() as work:
        proc = subprocess.Popen(argv, cwd=work, env=env, start_new_session=True, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = monotonic() + 80
        pending = prompt.encode()
        while True:
            try:
                out, diag = proc.communicate(pending, timeout=.3)
                break
            except subprocess.TimeoutExpired:
                pending = None
                abort = stopped is not None and stopped.is_set()
                if not abort and monotonic() < deadline:
                    continue
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                raise ValueError("cancelled" if abort else "provider_timeout") from None
        if proc.returncode or not out.strip():
            hint = (out + diag).decode(errors="ignore").lower()
            if any(s in hint for s in ("quota", "rate limit", "capacity", "usage limit", "credits")):
                raise ValueError("usage_limit")
            if any(s in hint for s in ("login", "auth", "sign in", "unauthorized")):
                raise ValueError("login_required")
            raise ValueError("provider_failed")
        return out.decode().strip()


def query(name, prompt, *, stopped=None, schema=None):
    if stopped is not None and stopped.is_set():
        raise ValueError("cancelled")
    if name == "ollama":
        body = dict(model=os.getenv("SKYDIVE_OLLAMA_MODEL", "qwen2.5:1.5b"), prompt=prompt,
                    format=schema or "json", stream=False, options={"temperature": 0, "num_predict": 600 if schema else 220})
        request = Request("http://127.0.0.1:11434/api/generate", data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"})
        with build_opener(ProxyHandler({})).open(request, timeout=70) as response:
            raw = json.loads(response.read(65536))["response"]
    else:
        raw = run_cli(name, prompt, stopped=stopped)
    fenced = re.fullmatch(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.DOTALL)
    return json.loads(fenced[1] if fenced else raw, object_pairs_hook=_unique_object)


def ask(name, instruction):
    if not valid_text(instruction):
        raise ValueError("invalid_instruction")
    obj = query(name, OPTIONS + json.dumps(instruction, ensure_ascii=False))
    if type(obj) is dict and obj.keys() == {"answer"} and valid_text(obj["answer"]):
        return obj["answer"]
    return plan(obj)
