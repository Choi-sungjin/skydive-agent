"""Opt-in black-box visual trials. Real microphone and models, private simulation windows only.

The goals below specify outcomes. No engine, camera, route, tool, or reply is mocked.
A test-only observer checks private scene state after the model has committed its actions.
"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from skydive.automatic import DesktopSession, AVAILABLE  # noqa: E402
from skydive.cleanup import cleanup_test_results  # noqa: E402
from skydive.engine import Engine  # noqa: E402
from skydive.live_browser import LiveBrowser  # noqa: E402
from skydive.listening import Listener  # noqa: E402
from skydive.steering import Steering  # noqa: E402

SITES = ("https://numpy.org/", "https://scipy.org/")
GOALS = {
    "mujoco": (
        "MuJoCo에서 날아가는 물체와 같은 색으로 궤적을 켜 줘. 중력을 올려 줘. 이후 음성은 중력 방향 수정이야. "
        "이미 열려 있는 브라우저의 사이트 이름도 영상에서 확인해 TextEdit에 그 이름과 관찰 결과를 메모해 줘."
    ),
    "gazebo": (
        "Gazebo 비행 영상에서 물체가 수평으로 이동하는 방향 쪽에 착륙 표적을 놓아 줘. "
        "발사 높이를 올려 줘. 이후 음성 지시는 높이 수정이야. "
        "최종 궤적 데이터를 Foxglove에서 열고 재생해 줘."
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


def trial(profile, mode, path, *, after_effect=False, decisions=6):
    # Parallel test workers may infer at the same time, but the microphone,
    # foreground and focus-changing actions must have a single test owner.
    mutex = ROOT / ".build" / "physics-test.lock"
    mutex.parent.mkdir(exist_ok=True)
    lease = mutex.open("a")
    held = False
    waiting = 0.0

    def exclusive():
        nonlocal held, waiting
        if not held:
            begin = monotonic()
            fcntl.flock(lease, fcntl.LOCK_EX)
            waiting += monotonic() - begin
            held = True

    def release():
        nonlocal held
        if held:
            fcntl.flock(lease, fcntl.LOCK_UN)
            held = False

    exclusive()
    from skydive.sim_control import Lab
    session = DesktopSession(profile)
    session.lab = Lab(session)  # Explicitly opt into the historical, non-native experiment.
    engine = Engine()
    control = engine.steering = Steering(engine.stopped)
    ready, played, heard, ended = Event(), Event(), Event(), Event()
    times = {}
    errors = []
    operations = []
    earlier = []
    pids = []
    site = None
    physics = {}
    has_observation = False
    verified_log = False

    def fail(code):
        errors.append(code)
        engine.stopped.set()
        control.silence(reset=True)

    def event(kind, text):
        if ended.is_set() or heard.is_set():
            return
        if kind == "ready":
            ready.set()
        elif kind == "error":
            fail(text)
            ready.set()
        elif kind == "speech_start" and played.is_set() and "onset" not in times:
            times["onset"] = monotonic()
            control.speaking()
        elif kind == "text" and played.is_set():
            if "onset" not in times or re.sub(r"[\s,.?!。]+", "", text) != "내리다":
                fail("phrase_mismatch")
                return
            times["stt"] = monotonic()
            if control.submit(text, voice=True) != "accepted":
                fail("late_update")
                return
            heard.set()
            listener.stop()
        elif kind == "no_speech" and "onset" in times:
            control.silence()
            times.pop("onset", None)

    def play():
        if ended.wait(0.0 if after_effect else 0.38):
            return
        played.set()
        try:
            subprocess.run(["/usr/bin/afplay", str(path)], timeout=6, check=True)
        except (OSError, subprocess.SubprocessError):
            fail("playback_error")
        if not heard.wait(14) and not ended.is_set():
            fail("speech_timeout")

    def progress(row):
        phase, action = row["phase"], row.get("action")
        if phase in ("thinking", "verified", "retry", "interrupted"):
            print(profile, mode, round(monotonic() - start, 2), phase, action, row["app"], flush=True)
        if phase == "watching" and not ready.wait(25):
            fail("microphone_timeout")
        if phase == "thinking" and row.get("revision"):
            times["turn_count"] = times.get("turn_count", 0) + 1
            if times["turn_count"] > decisions:
                fail("decision_budget")
                return
        if phase == "thinking" and "first" not in times:
            if row["app"] != mode:
                fail("wrong_start")
                return
            times["first"] = monotonic()
            if not after_effect:
                Thread(target=play, daemon=True).start()
        if phase == "verified" and not row.get("revision") and after_effect:
            earlier.append(action)
            if action not in ("observe", "finish", "blocked") and "first_done" not in times:
                times["first_done"] = monotonic()
                Thread(target=play, daemon=True).start()
        if phase == "interrupted":
            times.setdefault("interrupt", monotonic())
        if phase == "thinking" and row.get("revision"):
            times.setdefault("fresh", monotonic())
            release()
        if phase == "acting" and action not in ("observe", "finish", "blocked"):
            exclusive()
        if phase == "acting" and not after_effect and (not heard.is_set() or not row["revision"]):
            fail("premature_action")
        if phase == "verified" and row["revision"]:
            operations.append(action)
            if action not in ("finish", "observe", "blocked"):
                times.setdefault("action", monotonic())
            if action in ("gravity_down", "height_down"):
                times.setdefault("correction", monotonic())
            if action == "finish":
                times["finish"] = monotonic()

    listener = Listener(event)
    receipt = {}
    start = monotonic()
    waiting = 0.0
    try:
        with cleanup_test_results() as cleanup:
            try:
                if mode == "mujoco":
                    site = secrets.choice(SITES)
                    browser = session.browser = LiveBrowser((), auto_navigation=True)
                    result = browser.navigate_public(site, agent=profile)
                    if not result.get("ok") or not browser.bring_front():
                        raise ValueError("reference_unavailable")
                    pids.append(browser.process_id())
                session.pin()
                listener.start()
                receipt = engine.perform(session.prepare(GOALS[mode]), automatic=session, progress=progress)
                times["end"] = monotonic()
                if session.lab:
                    lab = session.lab
                    for key, w in lab.windows.items():
                        if w.proc:
                            pids.append(w.proc.pid)
                        if w.frames:
                            physics[key] = w.frames[-1][0]["state"].copy()
                    if lab.fox and lab.fox.process:
                        pids.append(lab.fox.process.pid)
                        verified_log = bool(
                            "log_play" in receipt.get("verified", [])
                            and lab.fox.recording
                            and lab.playback_verified
                        )
            except (OSError, ValueError, RuntimeError) as exc:
                errors.append(str(exc) if re.fullmatch("[a-z_]{1,60}", str(exc)) else type(exc).__name__)
            finally:
                exclusive()
                ended.set()
                listener.stop()
                listener.closed.wait(4)
                session.close()
                engine.close()
    finally:
        release()
        lease.close()
        ended.set()
        listener.stop()
    state = physics.get(mode, {})
    vids = receipt.get("video", [])
    steps = receipt.get("steps", [])
    direct = bool(
        vids
        and vids[0]["app"] == mode
        and vids[0].get("moving")
        and all(v.get("realtime") and v["frames"] >= 2 for v in vids)
    )
    correct_visual = correct_update = other_app = False
    ground = None
    if mode == "mujoco":
        ground = state.get("colour")
        correct_visual = bool(ground and state.get("trail") == ground)
        correct_update = (
            "gravity_down" in operations
            and state.get("gravity", 100) < 9.81 + 2 * earlier.count("gravity_up")
            and "gravity_up" not in operations
        )
        artifact = receipt.get("artifacts", {}).get("note", "")
        if re.fullmatch(r"[0-9a-f]{16}/Skydive-[0-9a-f]{8}\.txt", artifact) and site:
            note = Path.home() / ".local/share/skydive-agent/missions" / artifact
            expected = site.split("/")[2].split(".")[0]
            static = note.read_text().casefold() if note.is_file() and note.resolve() == note else ""
            names = {url.split("/")[2].split(".")[0] for url in SITES}
            has_observation = len(static.split()) >= 2 and bool(
                static.replace(expected, "").strip(" .:-\n")
            )
            other_app = bool(
                "browser" in [v["app"] for v in vids]
                and "note" in receipt.get("verified", [])
                and {key for key in names if key in static} == {expected}
                and has_observation
            )
    elif mode == "gazebo":
        ground = {1: "right", -1: "left"}.get(state.get("direction"))
        correct_visual = bool(ground and state.get("target") == ground)
        correct_update = (
            "height_down" in operations
            and state.get("height", 100) < 1.5 + 0.5 * earlier.count("height_up")
            and "height_up" not in operations
        )
        other_app = verified_log
    closed = [gone(pid) for pid in pids]
    clean = cleanup.get("ok") and listener.closed.is_set() and all(closed)
    changed = (
        "interrupt" in times
        if not after_effect
        else times.get("first_done", float("inf")) < times.get("onset", 0)
        and ("height_up" if mode == "gazebo" else "gravity_up") in earlier
    )
    evidence = all(
        (
            receipt.get("ok"),
            heard.is_set(),
            control.received == 1,
            changed,
            not errors,
            direct,
            "fresh" in times,
            "finish" in times,
            correct_visual,
            correct_update,
            other_app,
            clean,
            all(s.get("origin") == "visual" for s in steps if s.get("ok")),
        )
    )
    metrics = {
        key: round((times[right] - times[left]) * 1000)
        for left, right, key in (
            ("onset", "interrupt", "cancel_ms"),
            ("onset", "stt", "speech_ms"),
            ("stt", "fresh", "video_ms"),
            ("fresh", "action", "model_action_ms"),
            ("stt", "action", "first_effect_ms"),
            ("stt", "correction", "correction_ms"),
            ("onset", "action", "onset_to_effect_ms"),
            ("stt", "finish", "finish_ms"),
        )
        if right in times and left in times
    }
    row = dict(
        profile=profile,
        model=receipt.get("model"),
        test=mode,
        ok=evidence,
        source="physical_mic",
        stt=heard.is_set(),
        interrupted="interrupt" in times,
        direct=direct,
        transport=receipt.get("transport"),
        playback_fps=[v.get("playback_fps", v["fps"]) for v in vids],
        frames=[v["frames"] for v in vids],
        ages=[v["age_ms"] for v in vids],
        views=[v["app"] for v in vids],
        note_has_body=has_observation if mode == "mujoco" else None,
        ground=ground,
        visual_match=correct_visual,
        update_match=correct_update,
        cross_app=other_app,
        max_decisions=decisions,
        steps=operations,
        prior_steps=earlier,
        after_effect=after_effect,
        seconds=round(times.get("end", monotonic()) - start, 2),
        closed=clean,
        wait_for_desktop_ms=round(waiting * 1000),
        apps_closed=sum(closed),
        document_windows=cleanup.get("closed", 0),
        retries=[s["error"] for s in steps if not s["ok"]],
        error=errors[0] if errors else receipt.get("error"),
        **metrics,
    )
    print(json.dumps(row, ensure_ascii=False), flush=True)
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--microphone", action="store_true", required=True)
    parser.add_argument("--decisions", type=int, choices=range(2, 10), default=6)
    parser.add_argument("--after-effect", action="store_true")
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--live", choices=AVAILABLE, nargs="+", required=True)
    parser.add_argument("--tasks", choices=list(GOALS), nargs="+", required=True)
    parser.add_argument("--warm-muse", action="store_true")
    args = parser.parse_args()
    path = args.audio.resolve(strict=True)
    if not path.is_file() or path.suffix.lower() != ".wav" or path.stat().st_size > 2_000_000:
        parser.error("Use a short human pronunciation file.")
    if args.warm_muse:
        if args.live != ["muse-glimmer-1.5"]:
            parser.error("Muse preparation only applies to its own local profile")
        warm = DesktopSession(args.live[0])
        started = monotonic()
        try:
            if not warm.warm_muse():
                raise SystemExit("warmup not started")
            warm.loader.join(185)
            if not warm.loaded:
                raise SystemExit("warmup failed")
            print("cold preparation", args.live[0], round(monotonic() - started, 3), flush=True)
        finally:
            warm.close()
    failures = []
    for profile in args.live:
        for mode in args.tasks:
            if not trial(profile, mode, path, after_effect=args.after_effect, decisions=args.decisions):
                failures.append((profile, mode))
    print("failed", failures, flush=True)
    raise SystemExit(bool(failures))
