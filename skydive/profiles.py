"""One local catalogue for display and routing. Only opaque IDs cross the command boundary."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    agent: str
    model: str
    account: str
    slot: str = ""
    model_id: str = ""

    @property
    def name(self):
        if self.agent == "로컬":
            return "로컬 명령"
        return " · ".join((self.agent, self.model, self.account))


# These IDs point to previously configured login slots. No identities, credentials,
# user-entered paths, or provider-generated labels are needed in either picker.
CATALOG = {
    "local": Profile("로컬", "기기 명령", "이 Mac"),
    "gemini-helium-xhigh": Profile("Gemini", "Helium XHigh", "계정 1", "gemini-first", "gemini-helium-xhigh"),
    "gemini-helium-xhigh-2": Profile("Gemini", "Helium XHigh", "계정 2", "gemini-second", "gemini-helium-xhigh"),
    "gemini-first": Profile("Gemini", "Neon High", "계정 1", "gemini-first", "gemini-4-neon-high"),
    "gemini-second": Profile("Gemini", "Neon High", "계정 2", "gemini-second", "gemini-4-neon-high"),
    "claude-personal": Profile("Claude", "기본 모델", "개인", "claude-personal"),
    "claude-team": Profile("Claude", "기본 모델", "팀", "claude-team"),
}
for family in ("Opus", "Sonnet"):
    for login in ("claude-personal", "claude-team"):
        variant = family.lower() + "-5-5"
        CATALOG[f"{login}-{variant}"] = Profile(
            "Claude", f"{family} 5.5", CATALOG[login].account, login, "claude-" + variant
        )

CATALOG["codex"] = Profile("Codex", "기본 모델", "현재 계정")
# Image-capable selections. Explicit choices must also pass the app-server
# model readback. The default continues to follow the local CLI.
for version in ("6.3-astra", "6.2-sol", "6.2-astra", "6.1-terra", "6.1-sol",
                "6-astra", "6-sol", "6-luna", "5.6-luna"):
    release, family = version.split("-")
    CATALOG["codex-gpt-" + version] = Profile(
        "Codex", "GPT-" + release + " " + family.title(), "현재 계정", model_id="gpt-" + version
    )

CATALOG.update({
    "grok": Profile("Grok", "Grok 4.6", "현재 계정", model_id="grok-4.6"),
    "muse-glimmer-1.5": Profile("Muse", "Glimmer 1.5 · 30B", "이 Mac", model_id="muse-glimmer-1.5:30b"),
    "ollama-vl": Profile("Qwen", "Qwen3-VL · 2B", "이 Mac", model_id="qwen3-vl:2b-instruct"),
})


def members(agent):
    return tuple(key for key, profile in CATALOG.items() if profile.agent == agent)


GEMINI = members("Gemini")
CLAUDE = members("Claude")
CODEX = members("Codex")


def choices(keys):
    """Project only permitted routes, in one consistent order across surfaces."""
    allowed = frozenset(keys)
    return [dict(id=key, name=p.name, agent=p.agent, model=p.model, account=p.account)
            for key, p in CATALOG.items() if key in allowed]
