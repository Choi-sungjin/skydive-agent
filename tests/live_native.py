"""Opt-in real-app trials with an acoustic correction, no prescribed move list.

These tests request outcomes; neither an app action nor a model reply is injected.
Only an allowlisted public utterance may be sent outside the microphone process.
"""

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from skydive.automatic import AVAILABLE, DesktopSession  # noqa: E402
from skydive.engine import Engine  # noqa: E402
from skydive.listening import Listener  # noqa: E402
from skydive.live_browser import LiveBrowser  # noqa: E402
from skydive.native_apps import APPS, RealApps, normalized  # noqa: E402
from skydive.steering import Steering  # noqa: E402

SITES = {
    "python": "https://www.python.org/about/",
    "numpy": "https://numpy.org/",
    "scipy": "https://scipy.org/",
}
GOALS = {
    "open": (
        "Gazebo Sim, MuJoCo, Foxglove, 브라우저의 실제 영상을 보고 각 앱을 적어도 한 번씩 조작해서 "
        "실험을 살펴봐. 어떤 동작과 순서가 좋을지 네가 정해. 웹사이트의 영문 이름과 관찰 결과를 알려줘. "
        "뒤이어 말하는 단어는 MuJoCo 재생 속도에 대한 수정 지시야."
    ),
    "cue": (
        "MuJoCo, Gazebo Sim, 브라우저, Foxglove를 오가면서 네가 정한 관점으로 움직임을 점검해 줘. "
        "네 앱을 각각 조작해. 동작과 순서는 자유야. 화면 속 사이트의 영문 이름과 관찰한 내용을 알려줘. "
        "내가 '내리다'라고 말하면 MuJoCo 재생 속도를 낮춰. 말하기 전에는 배속을 바꾸지 마."
    ),
}


def gone(pid):
    if not pid or pid < 2:
        return False
    for _ in range(25):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        sleep(0.08)
    return False


def trial(profile, case, path, session, which, budget=5):
    engine = Engine()
    steering = engine.steering = Steering(engine.stopped)
    ready, heard, played, done = Event(), Event(), Event(), Event()
    times = {}
    log = []
    errors = []

    def fail(reason):
        errors.append(reason)
        engine.stopped.set()
        steering.silence(reset=True)

    def event(kind, text):
        if done.is_set() or heard.is_set():
            return
        if kind == "ready":
            ready.set()
        elif kind == "error":
            fail(text)
            ready.set()
        elif kind == "speech_start" and played.is_set() and "onset" not in times:
            times["onset"] = monotonic()
            steering.speaking()
        elif kind == "no_speech" and "onset" in times:
            steering.silence()
            times.pop("onset", None)
        elif kind == "text" and played.is_set():
            if "onset" not in times or normalized(text) != "내리다":
                fail("phrase_mismatch")
                return
            times["heard"] = monotonic()
            if steering.submit(text, voice=True) != "accepted":
                fail("late_update")
                return
            heard.set()
            listener.stop()

    def speak():
        if done.is_set():
            return
        listener.start()
        if not ready.wait(25) or errors:
            fail("listener_unavailable")
            return

        def play():
            if done.wait(0.12 if case == "cue" else 0.45):
                return
            played.set()
            try:
                subprocess.run(["/usr/bin/afplay", str(path)], timeout=7, check=True)
            except (OSError, subprocess.SubprocessError):
                fail("playback_failed")
                return
            if not heard.wait(14) and not done.is_set():
                fail("no_accepted_speech")

        Thread(target=play, daemon=True).start()

    def progress(s):
        phase, action = s["phase"], s["action"]
        if phase in ("thinking", "verified", "retry", "interrupted"):
            print(profile, case, round(monotonic() - started, 2), phase, action, flush=True)
        if phase == "watching" and case == "open" and "armed" not in times:
            # Prepare the listener before a fresh decision frame is chosen.
            times["armed"] = monotonic()
            listener.start()
            if not ready.wait(24):
                fail("listener_timeout")
        if phase == "thinking":
            times["decisions"] = times.get("decisions", 0) + 1
            if times["decisions"] > budget:
                fail("decision_budget")
            if "first_think" not in times:
                times["first_think"] = monotonic()
                if case == "open":
                    speak()
            if s.get("revision"):
                times.setdefault("revised_think", monotonic())
        if phase == "interrupted":
            times.setdefault("interrupt", monotonic())
        if phase == "verified" and "." in action:
            log.append([action, s["revision"]])
            if case == "cue" and len(log) == 1:
                times["first_effect"] = monotonic()
                speak()
            if s["revision"] and heard.is_set():
                times.setdefault("new_move", monotonic())
                if action == "mujoco.slower":
                    times.setdefault("changed", monotonic())
        if phase == "verified" and action == "finish":
            times["finish"] = monotonic()

    listener = Listener(event)
    started = monotonic()
    r = {}
    try:
        session.pin()
        r = engine.perform(session.prepare(GOALS[case]), progress=progress, automatic=session)
    except (ValueError, RuntimeError, OSError) as exc:
        errors.append(type(exc).__name__)
    finally:
        done.set()
        listener.stop()
        if "armed" in times or "first_effect" in times:
            listener.closed.wait(5)
        engine.close()
    native = r.get("native", {})
    calls = native.get("verified_moves", [])
    apps = {x["move"].split(".")[0] for x in calls}
    reply = r.get("summary", "").casefold().replace(" ", "")
    matched = {s for s in SITES if s in reply} == {which}
    clips = r.get("video", [])
    video = bool(clips) and all(
        v.get("realtime")
        and v["frames"] >= 2
        and set(v["windows"]) == set(APPS)
        and all(end > first for first, end in v["ranges"].values())
        for v in clips
    )
    changed = bool(
        "changed" in times
        and sum(move == "mujoco.slower" for move, _ in log) == 1
        and not any(move == "mujoco.faster" and rev for move, rev in log)
        and not any(move.endswith(".slower") and not rev for move, rev in log)
    )
    ordered = (
        "interrupt" in times
        if case == "open"
        else times.get("first_effect", float("inf")) < times.get("onset", 0)
    )
    success = bool(
        r.get("ok")
        and not errors
        and heard.is_set()
        and ordered
        and changed
        and matched
        and video
        and apps == set(APPS)
        and all(c["source"] in ("voice_binding", "native_video") for c in calls)
        and "finish" in times
        and listener.closed.is_set()
    )
    metrics = {
        key: round((times[end] - times[begin]) * 1000)
        for begin, end, key in (
            ("onset", "heard", "stt_ms"),
            ("onset", "interrupt", "cancel_ms"),
            ("heard", "new_move", "first_ms"),
            ("heard", "changed", "correction_ms"),
            ("onset", "changed", "speech_to_effect_ms"),
            ("heard", "finish", "complete_ms"),
        )
        if begin in times and end in times
    }
    report = dict(
        profile=profile,
        model=r.get("model", ""),
        trial=case,
        decision_limit=budget,
        ok=success,
        microphone=heard.is_set(),
        voice_during_work=ordered,
        corrected=changed,
        direct_video=video,
        recognized_site=matched,
        site=which,
        actions=calls,
        apps=sorted(apps),
        media=r.get("transport"),
        source_frames=native.get("frame_slots", {}),
        packets=native.get("frames_received", {}),
        updates=native.get("updates"),
        local_inference=native.get("local_inference", []),
        clips=[{k: x[k] for k in ("frames", "age_ms", "ranges", "detail_view")} for x in clips],
        retry_errors=[s["error"] for s in r.get("steps", []) if "error" in s],
        error=errors[0] if errors else r.get("error"),
        mic_closed=listener.closed.is_set(),
        seconds=round(monotonic() - started, 2),
        **metrics,
    )
    print(json.dumps(report), flush=True)
    return success


def group(profile, cases, path, warm, budget=5):
    manager = DesktopSession(profile)
    manager.browser = LiveBrowser((), auto_navigation=True)
    hardware = manager.real_apps = RealApps(manager.browser)
    failed = []
    pids = []
    start = monotonic()
    try:
        if warm and profile == "muse-glimmer-1.5":
            manager.warm_muse()
            manager.loader.join(185)
            if not manager.loaded:
                raise RuntimeError("preparation_failed")
            print("warm seconds", round(monotonic() - start, 2), flush=True)
        websites = secrets.SystemRandom().sample(list(SITES), len(cases))
        for case, which in zip(cases, websites):
            hardware.prepare(APPS, profile, lambda: None, url=SITES[which])
            for w in hardware.bindings.values():
                if w.pid not in pids:
                    pids.append(w.pid)
            print(profile, "ready", case, round(monotonic() - start, 2), flush=True)
            if not trial(profile, case, path, manager, which, budget):
                failed.append(case)
    finally:
        manager.close()
        closed = [gone(pid) for pid in pids]
        print(
            json.dumps(
                dict(
                    profile=profile,
                    cleanup=True,
                    verified=len(closed) == 4 and all(closed),
                    closed=sum(closed),
                )
            ),
            flush=True,
        )
    return not failed and all(closed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", choices=AVAILABLE, nargs="+", required=True)
    parser.add_argument("--cases", choices=list(GOALS), nargs="+", default=["open", "cue"])
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--microphone", action="store_true", required=True)
    parser.add_argument("--warm-muse", action="store_true")
    parser.add_argument("--decisions", type=int, choices=range(1, 19), default=5)
    args = parser.parse_args()
    path = args.audio.resolve(strict=True)
    if not path.is_file() or path.suffix.lower() != ".wav" or path.stat().st_size > 2_000_000:
        raise SystemExit("Use a short public pronunciation file.")
    failures = []
    for profile in args.live:
        try:
            if group(profile, args.cases, path, args.warm_muse, args.decisions):
                continue
        except Exception as exc:
            print(
                profile,
                "setup_failed",
                type(exc).__name__,
                str(exc) if str(exc).isidentifier() else "",
                flush=True,
            )
        failures.append(profile)
    print("failed", failures, flush=True)
    raise SystemExit(bool(failures))
