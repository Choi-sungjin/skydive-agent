"""Opt-in public-page goal. The agent determines its route from direct video."""
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(profile):
    from skydive.engine import Engine
    from skydive.live_scope import live_goal
    from skydive.acp import HELIUM
    scope = live_goal(dict(planner=profile, documents=True, sites=["https://www.python.org/"], limit=14,
                           goal="Python 공식 사이트에서 About 페이지를 찾아 그 페이지의 첫 제목과 Python의 특징을 "
                                "확인해 줘. 읽은 내용을 바탕으로 한국어 메모를 TextEdit으로 만들어 줘. "
                                "메모를 만든 다음에는 브라우저로 돌아가 실제 페이지 제목을 다시 확인해서 알려줘."))
    engine = Engine()
    try:
        data = engine.perform(scope, progress=lambda p: print(p["step"], p["app"], p["phase"], flush=True))
        assert data["ok"] and data["model"] == HELIUM
        assert data["settings"] == {"model":"gemini-helium","thought_level":"xhigh"}
        assert data["video_clips"] >= 3 and all(v["mime"] == "video/mp4" for v in data["video"])
        apps = [event["app"] for event in data["video"]]
        assert "editor" in apps and "browser" in apps[apps.index("editor")+1:]
        assert "About Python" in data["summary"]
        note = Path.home() / ".local/share/skydive-agent/missions" / data["artifacts"]["note"]
        assert "Python" in note.read_text(encoding="utf-8")
        print(json.dumps({key:data[key] for key in ("model","settings","steps","video")}))
    finally:
        engine.close()


if __name__ == "__main__":
    if sys.argv[1:] not in (["--live","1"],["--live","2"]) or not __debug__:
        raise SystemExit("Read the live video permissions before using --live 1 or --live 2.")
    run("gemini-helium-xhigh" + ("-2" if sys.argv[2] == "2" else ""))
