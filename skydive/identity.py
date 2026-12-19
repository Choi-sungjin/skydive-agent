"""Tiny cursor badges. Keep the original handle in the request and receipt."""
import re

PALETTE = {"Helium": "#245aca", "Helium 2": "#663bbb", "Codex": "#14675f", "Claude 1": "#ad4928", "Claude 2": "#903678",
           "Gemini 1": "#245aca", "Gemini 2": "#663bbb", "Grok": "#334155",
           "Muse":"#704192", "Ollama": "#276335", "로컬": "#116675"}


def badge(name):
    raw = name.strip()
    if raw.startswith("atlas.skydive_task_") and raw.count(".") >= 2:
        raw = raw.split(".", 2)[2]
    value = raw.lower()
    secondary = any(part in value for part in ("team", "팀", "second")) or value.endswith("2")
    if "muse-glimmer" in value:
        return "Muse"
    if "ollama-vl" in value or "qwen3-vl" in value:
        return "Qwen VL"
    if "claude" in value or "anthropic" in value:
        return "Claude 2" if secondary else "Claude 1"
    if "helium" in value:
        return "Helium 2" if secondary else "Helium"
    if "gemini" in value or "antigravity" in value:
        return "Gemini 2" if secondary else "Gemini 1"
    for key, tag in (("codex", "Codex"), ("chatgpt", "GPT"), ("openai", "GPT"),
                     ("grok", "Grok"), ("ollama", "Ollama"), ("hermes", "Hermes"),
                     ("cursor", "Cursor"), ("로컬", "로컬"), ("local", "로컬")):
        if key in value:
            return tag
    if value.startswith("atlas"):
        num = re.search(r"task[_-]?(\d{1,2})$", value)
        return "Atlas " + num[1] if num else "Atlas"
    return (re.split(r"[ ._-]", raw)[0] or "Agent")[:8]


def color(name):
    short = badge(name)
    if short in PALETTE:
        return PALETTE[short]
    return ("#2155c9", "#8356ae", "#11675e", "#8c461f")[sum(map(ord, short)) % 4]
