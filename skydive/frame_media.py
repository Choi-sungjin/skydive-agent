"""Visual planning on ordered RGB samples of a live window.

A model that accepts multiple image blocks receives every sample in order.
There is no still-image capture path or text-only fallback on a visual turn.
"""

from .profiles import CATALOG, CLAUDE, CODEX

LOCAL = "ollama-vl"
MUSE = "muse-glimmer-1.5"
LOCALS = (LOCAL, MUSE)
PROFILES = (*CODEX, *CLAUDE, "grok", *LOCALS)
TRANSPORT = "ordered-rgb"
TERMINAL = frozenset(("artifact_changed", "unsupported_frame_profile", "unsupported_media_format",
                      "video_transport_unavailable", "invalid_frames", "incomplete_video", "cancelled",
                      "unexpected_provider_tool", "model_not_confirmed", "provider_timeout", "usage_limit",
                      "screen_permission_required", "screen_recording_permission_required", "provider_failed",
                      "login_required", "subscription_login_required", "provider_unavailable", "ollama_model_missing",
                      "ollama_vision_model_required", "ollama_unavailable", "window_unavailable",
                      "browser_not_visible", "browser_closed", "selected_window_changed", "planner_blocked"))


def notice(planner):
    if planner in LOCALS:
        return "선택한 창의 연속 영상 프레임을 이 Mac에서 실행되는 모델에 전달합니다. 민감한 화면은 제외하세요."
    vendor = {"Codex":"OpenAI", "Claude":"Anthropic", "Grok":"xAI"}[CATALOG[planner].agent]
    return (f"목표·컨텍스트와 선택한 창의 실제 영상 프레임이 {vendor}에 시간순으로 전송됩니다. "
            "개인정보는 가리세요. 모델 사용량이 차감될 수 있습니다.")


def validate(name, raw):
    if type(raw) is not bool or (raw and name not in PROFILES) or (not raw and name in LOCALS):
        raise ValueError("unsupported_frame_profile")
    return raw


def ready(name):
    from .video import availability
    if name not in PROFILES:
        return "unsupported_frame_profile"
    info = availability(sequence=True)
    if not info.get("ok") or not info.get("permission"):
        return info.get("error") or "screen_recording_permission_required"
    if (info.get("width"),info.get("height"),info.get("fps"),info.get("format")) != (768,480,2,"BGRA"):
        return "build_native_first"
    try:
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        return "frame_dependencies_required"
    return None


def ask(name, prompt, frames, stopped, *, fps=2, schema=None, feed=None):
    """Return raw text and a provider-confirmed model ID when available."""
    if stopped.is_set():
        raise ValueError("cancelled")
    if name not in PROFILES:
        raise ValueError("unsupported_frame_profile")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 64000:
        raise ValueError("invalid_prompt")
    if frames is not None:
        import numpy as np
        if (not isinstance(frames, np.ndarray) or frames.dtype != np.uint8 or frames.ndim != 4
                or not 2 <= len(frames) <= 18 or frames.shape[-1] != 3
                or type(fps) not in (float, int) or not 0 < fps <= 12):
            raise ValueError("invalid_frames")
    if name == MUSE:
        from . import muse_media
        return muse_media.ask(prompt, frames, fps, stopped, schema=schema)
    if name == LOCAL:
        from . import ollama_media
        return ollama_media.ask(ollama_media.MODEL, prompt, frames, fps, stopped, schema=schema)
    if name in CODEX:
        from . import codex_media
        options = {"feed": feed} if feed is not None else {}
        if name != "codex":
            options["profile_id"] = name
        return codex_media.ask(prompt, frames, fps, stopped, **options)
    if name.startswith("claude-"):
        from . import claude_media
        return claude_media.ask(name, prompt, frames, fps, stopped)
    if name == "grok":
        from . import grok_media
        if frames is None:
            return grok_media.ask(prompt, frames, fps, stopped, initial=True)
        return grok_media.ask(prompt, frames, fps, stopped)
    raise ValueError("unsupported_frame_profile")
