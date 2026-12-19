"""The local user chooses an app with NSOpenPanel. No path or bundle comes from a model."""
import json
from pathlib import Path
import re
import subprocess
from threading import Event, Thread

from .ipc import _unique_object
from .live_scope import local_windows


HELPER = Path(__file__).resolve().parents[1] / ".build/choose-application"
ERRORS = {
    "cancelled":"앱 선택을 취소했습니다.",
    "window_unavailable":"앱에서 창을 연 뒤 목록을 새로고침하세요.",
    "app_not_allowed":"이 앱은 라이브 제어에서 사용할 수 없습니다.",
    "ambiguous_window":"겹친 창을 구분할 수 없습니다. 위치를 바꾼 뒤 목록을 새로고침하세요.",
    "untrusted_application":"설치된 앱의 서명을 확인할 수 없습니다.",
    "launch_failed":"앱을 열지 못했습니다. 직접 연 뒤 목록을 새로고침하세요.",
    "build_native_first":"앱 선택 도구가 없습니다. Skydive를 다시 빌드하세요.",
    "accessibility_required":"Mac의 손쉬운 사용 권한을 확인하세요.",
    "protected_window":"보호된 창입니다. 공유할 다른 창을 선택하세요.",
}


def pick(cancel):
    if not HELPER.is_file():
        raise ValueError("build_native_first")
    if cancel.is_set():
        raise ValueError("cancelled")
    with subprocess.Popen([HELPER],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          env={"HOME":str(Path.home()),"PATH":"/usr/bin:/bin"}) as proc:
        try:
            for _ in range(900):
                if cancel.is_set():
                    raise ValueError("cancelled")
                try:
                    output,_ = proc.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                raise ValueError("cancelled")
        finally:
            if proc.poll() is None:
                proc.kill()
    if len(output)>4096:
        raise ValueError("launch_failed")
    result = json.loads(output, object_pairs_hook=_unique_object)
    if type(result) is not dict:
        raise ValueError("launch_failed")
    if proc.returncode or result.get("ok") is not True:
        raise ValueError(result.get("error","launch_failed"))
    pid,bundle = result.get("pid"),result.get("bundle")
    if (type(pid) is not int or pid<2 or type(bundle) is not str or
            not re.fullmatch(r"[A-Za-z0-9._-]{1,200}",bundle)):
        raise ValueError("launch_failed")
    return pid,bundle


def choose_app(dialog):
    from gi.repository import GLib
    if dialog.closed or dialog._busy:
        return
    cancel = Event()
    handler = dialog.connect("destroy",lambda *_:cancel.set())
    dialog._set_busy(True)
    dialog.info.set_text("앱을 연 뒤 공유할 창을 선택하세요. 화면은 아직 전송하지 않습니다.")
    parent = dialog.get_transient_for()
    for w in (dialog,parent):
        if w:
            w.set_keep_above(False)

    def finish(rows, identity, problem):
        if parent:
            parent.set_keep_above(True)
        if dialog.closed:
            return False
        dialog.disconnect(handler)
        dialog.set_keep_above(True)
        dialog.present()
        if problem:
            dialog._set_busy(False)
            dialog.info.set_text(ERRORS.get(problem,ERRORS["launch_failed"]))
            return False
        rows.sort(key=lambda r:(r["pid"],r["bundle"])!=identity)
        dialog.show_windows(rows,preferred=identity)
        if rows and (rows[0]["pid"],rows[0]["bundle"])==identity:
            dialog.info.set_text(f"‘{rows[0]['name']}’ 창을 목록 맨 위에 표시했습니다. 공유할 창을 선택하세요.")
        else:
            dialog.info.set_text(ERRORS["window_unavailable"])
        return False

    def run():
        try:
            identity = pick(cancel)
            rows = local_windows(strict=True)
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            GLib.idle_add(finish,[],None,str(exc))
        else:
            GLib.idle_add(finish,rows,identity,None)

    Thread(target=run,daemon=True,name="Skydive local app picker").start()
