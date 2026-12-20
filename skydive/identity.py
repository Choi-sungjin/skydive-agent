"""Representative names for on-screen pointers. Profile IDs stay in requests and receipts."""
import re

from .profiles import CATALOG

PALETTE = {"Gemini": "#245aca", "Codex": "#14675f", "Claude": "#ad4928",
           "Grok": "#334155", "Muse": "#704192", "Qwen": "#276335",
           "Ollama": "#276335", "로컬": "#116675"}
ALIASES = {
    "Gemini": ("gemini", "antigravity", "helium", "neon", "제미나이", "헬륨"),
    "Claude": ("claude", "anthropic", "opus", "sonnet", "클로드"),
    "Codex": ("codex", "코덱스"),
    "Grok": ("grok", "그록"),
    "Muse": ("muse", "glimmer", "뮤즈"),
    "Qwen": ("qwen", "ollama-vl"),
    "Ollama": ("ollama",),
    "GPT": ("chatgpt", "openai", "gpt-"),
    "Hermes": ("hermes",),
    "Cursor": ("cursor",),
    "로컬": ("로컬", "local"),
    "Atlas": ("atlas",),
}


def badge(name):
    raw = name.strip()
    if raw.startswith("atlas.skydive_task_") and raw.count(".") >= 2:
        raw = raw.split(".", 2)[2]
    value = raw.casefold()
    if value in CATALOG:
        return CATALOG[value].agent
    if value.startswith("ollama") and "qwen" in value:
        return "Qwen"
    for row in CATALOG.values():
        if row.model_id and row.model_id == value:
            return row.agent
    # Legacy display labels and short Atlas sender tags may lack a route ID.
    for agent, names in ALIASES.items():
        if any(value.startswith(token) for token in names):
            return agent
    return (re.split(r"[ ._-]", raw)[0] or "Agent")[:8]


def color(name):
    short = badge(name)
    if short in PALETTE:
        return PALETTE[short]
    return ("#2155c9", "#8356ae", "#11675e", "#8c461f")[sum(map(ord, short)) % 4]
