"""Opt-in real-app trials with an acoustic correction, no prescribed move list.

These tests request outcomes; neither an app action nor a model reply is injected.
Only an allowlisted public utterance may be sent outside the microphone process.
"""

import argparse
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from skydive.automatic import AVAILABLE, DesktopSession  # noqa: E402
from skydive.engine import Engine  # noqa: E402
from skydive.listening import Listener  # noqa: E402
from skydive.live_browser import LiveBrowser  # noqa: E402
from skydive.native_apps import APPS, RealApps  # noqa: E402
from skydive.steering import Steering  # noqa: E402

SITES = {
    "python": "https://www.python.org/about/",
    "numpy": "https://numpy.org/",
    "scipy": "https://scipy.org/",
}
# Only the owner's outcome is given to the planner. Utterances, checks,
# websites and timing below are local to the observer, not the prompt.
TASK = (
    "Gazebo Sim, MuJoCo, Foxglove, 브라우저를 각각 조작해서 실험을 살펴봐. "
    "방법과 순서는 네가 정해. 첫 줄에는 보이는 사이트 영문 이름 하나만 적고 다음 줄에는 다른 앱에서 관찰한 점을 알려줘. "
)
GOALS = {
    "first": TASK + "음성은 Gazebo 시뮬레이션 재생 상태를 변경하는 지시야.",
    "faster": TASK + "재생 속도를 바꿀 때는 MuJoCo에 적용해.",
    "speed": TASK + "재생 속도를 바꿀 때는 MuJoCo에 적용해.",
    "forward": TASK + "음성은 Foxglove 재생 위치에 대한 수정이야.",
    "swap": TASK + "음성은 MuJoCo 카메라 시점에 적용해.",
}
GOALS["refresh-forward"] = GOALS["forward"]

# Public human recordings, independent from the local command parser.
PHRASES = {
    "refresh": ("refresh browser", {"browser.refresh"}),
    "first": ("지금 시작하다", {"gazebo.play"}),
    "faster": ("move faster", {"mujoco.faster"}),
    "speed": ("move faster", {"mujoco.faster"}),
    "forward": ("move forward", {"foxglove.forward"}),
    "swap": ("switch camera view", {"mujoco.top", "mujoco.side", "mujoco.back"}),
}


def audio_file(folder, key):
    name = "faster" if key == "speed" else key
    path = folder / f"phrase-{name}.wav"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
        raise ValueError("invalid_speech_material")
    with wave.open(str(path), "rb") as sound:
        if (sound.getnchannels() != 1 or sound.getsampwidth() != 2 or sound.getframerate() != 48000
                or not 4800 <= sound.getnframes() <= 48000 * 8):
            raise ValueError("invalid_speech_format")
    return path


def utterances(case):
    if case == "refresh-forward":
        return ["refresh", "forward"]
    return ["refresh", case] if case == "faster" else [case]


def normalized(text):
    # Commas between words are inserted by Whisper even for one phrase.
    return re.sub(r"[\s.!?,。]+", "", text.casefold())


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


def trial(profile, case, path, session, which, budget=5, *, fixed=False):
    engine = Engine()
    steering = engine.steering = Steering(engine.stopped)
    ready, done = Event(), Event()
    prompts = utterances(case)
    times = [dict() for _ in prompts]
    heard = [Event() for _ in prompts]
    errors = []
    active = -1
    attempts = 0
    finished = False

    def fail(reason):
        if not errors:
            errors.append(reason)
        engine.stopped.set()
        steering.silence(reset=True)

    def event(kind, text):
        if done.is_set():
            return
        if kind == "ready":
            ready.set()
        if kind == "error":
            fail(text)
            ready.set()
        if active < 0 or heard[active].is_set():
            return
        t = times[active]
        if kind == "speech_start" and "played" in t and "onset" not in t:
            t["onset"] = monotonic()
            steering.speaking()
        elif kind == "no_speech" and "onset" in t:
            steering.silence()
            t.pop("onset", None)
        elif kind == "text" and "played" in t:
            if "onset" not in t or normalized(text) != normalized(PHRASES[prompts[active]][0]):
                fail("phrase_mismatch")
                return
            t["heard"] = monotonic()
            if steering.submit(text, voice=True) != "accepted":
                fail("late_update")
                return
            heard[active].set()
            if active + 1 == len(prompts):
                listener.stop()

    def play(index):
        if done.wait(1.45):
            return
        times[index]["played"] = monotonic()
        try:
            subprocess.run(["/usr/bin/afplay", str(audio_file(path, prompts[index]))],
                           timeout=9, check=True)
        except (OSError, ValueError, EOFError, wave.Error, subprocess.SubprocessError):
            fail("playback_failed")
            return
        if not heard[index].wait(18) and not done.is_set():
            fail("no_accepted_speech")

    def progress(s):
        nonlocal attempts, active, finished
        phase, action, rev = s["phase"], s["action"], s.get("revision", 0)
        if phase in ("thinking", "verified", "retry", "interrupted"):
            print(profile, case, round(monotonic() - started, 2), phase, action, rev, flush=True)
        if phase == "watching" and not ready.is_set():
            listener.start()
            if not ready.wait(28):
                fail("listener_timeout")
        if phase == "thinking":
            attempts += 1
            if attempts > budget:
                fail("decision_budget")
            if rev < len(prompts) and rev == active + 1:
                active = rev
                times[active]["thinking"] = monotonic()
                Thread(target=play, args=(active,), daemon=True).start()
        if phase == "interrupted" and active >= 0 and "onset" in times[active]:
            times[active].setdefault("interrupt", monotonic())
        if phase == "verified" and "." in action and 0 < rev <= len(prompts):
            if action in PHRASES[prompts[rev-1]][1]:
                times[rev-1].setdefault("changed", monotonic())
        if phase == "verified" and action == "finish":
            finished = True

    listener = Listener(event, language="ko" if case == "first" else "en")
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
        if ready.is_set():
            listener.closed.wait(5)
        engine.close()
    native = r.get("native", {})
    calls = native.get("verified_moves", [])
    apps = {x["move"].split(".")[0] for x in calls}
    reply = r.get("summary", "").casefold().replace(" ", "")
    visible_names = {s for s in SITES if s in reply}
    matched = visible_names == {which}
    clips = r.get("video", [])
    video = bool(clips) and all(
        v.get("realtime")
        and v["frames"] >= 2
        and set(v["windows"]) == set(APPS)
        and all(end > first for first, end in v["ranges"].values())
        for v in clips
    )
    changes = []
    for idx, (key, t) in enumerate(zip(prompts, times), 1):
        matches = [c for c in calls if c["revision"] == idx and c["move"] in PHRASES[key][1]]
        source = "direct_speech" if key in ("refresh", "first") else "native_video"
        changes.append(dict(
            phrase=key,
            expected_source=source,
            heard=heard[idx-1].is_set(),
            interrupted=t.get("thinking", 0) < t.get("onset", 0) <= t.get("interrupt", 0)
                        and "onset" in t and "interrupt" in t,
            changed=len(matches) == 1 and matches[0]["source"] == source and "changed" in t,
            **{name: round((t[end]-t[start])*1000)
               for start, end, name in (("onset","heard","stt_ms"), ("onset","interrupt","cancel_ms"),
                                        ("heard","changed","correction_ms"), ("onset","changed","speech_ms"))
               if start in t and end in t}
        ))
    success = bool(
        r.get("ok") and not errors
        and all(x["heard"] and x["interrupted"] and x["changed"] for x in changes)
        and matched and video and apps == set(APPS)
        and finished and listener.closed.is_set()
    )
    report = dict(
        profile=profile,
        model=r.get("model", ""),
        trial=case,
        decision_limit=budget,
        ok=success,
        changes=changes,
        finished=finished,
        rolling=native.get("rolling", []),
        direct_video=video,
        recognized_site=matched,
        site_candidates=len(visible_names),
        site=which,
        fixed_site=fixed,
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
        mic_started=ready.is_set(),
        mic_closed=listener.closed.is_set(),
        seconds=round(monotonic() - started, 2),
    )
    print(json.dumps(report), flush=True)
    return success


def group(profile, cases, path, warm, budget=5, *, site=None):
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
        websites = [site] * len(cases) if site else []
        while len(websites) < len(cases):
            websites.extend(secrets.SystemRandom().sample(list(SITES), len(SITES)))
        for case, which in zip(cases, websites):
            hardware.prepare(APPS, profile, lambda: None, url=SITES[which])
            if case == "first":
                hardware.perform("gazebo.pause", profile, lambda: None)  # Known initial state.
            else:
                # Keep one physical scene moving while a decision is in flight.
                hardware.perform("gazebo.play", profile, lambda: None)
            for w in hardware.bindings.values():
                if w.pid not in pids:
                    pids.append(w.pid)
            print(profile, "ready", case, round(monotonic() - start, 2), flush=True)
            if not trial(profile, case, path, manager, which, budget, fixed=bool(site)):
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
    return not failed and len(closed) == 4 and all(closed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", choices=AVAILABLE, nargs="+", required=True)
    parser.add_argument("--cases", choices=list(GOALS), nargs="+", default=["first", "faster"])
    parser.add_argument("--site", choices=SITES, help="Repeat a specific page load without telling the model")
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--microphone", action="store_true", required=True)
    parser.add_argument("--warm-muse", action="store_true")
    parser.add_argument("--decisions", type=int, choices=range(1, 19), default=5)
    args = parser.parse_args()
    path = args.audio.resolve(strict=True)
    if not path.is_dir():
        raise SystemExit("Use a directory of public pronunciation files.")
    for key in {word for case in args.cases for word in utterances(case)}:
        audio_file(path, key)
    failures = []
    for profile in args.live:
        try:
            if group(profile, args.cases, path, args.warm_muse, args.decisions, site=args.site):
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
