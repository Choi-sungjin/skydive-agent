"""Serialize native builds and cold starts, including Finder and Terminal races."""
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

from .ipc import directory, exclusive_lock, request


def launch(start, timeout=90):
    root = directory()
    deadline = monotonic() + timeout
    while True:
        if request({"op": "show"}).get("ok") is True:
            return 0
        try:
            owner = exclusive_lock(root / "launcher.lock")
        except BlockingIOError:
            pass
        else:
            try:
                # An existing (or older) instance can still be shutting down.
                # Never replace its socket, seize focus twice or terminate it.
                try:
                    os.close(exclusive_lock(root / "desk.lock"))
                except BlockingIOError:
                    pass
                else:
                    if sys.platform == "darwin":
                        helper = Path(__file__).resolve().parents[1] / "build-native"
                        subprocess.run([helper, "--if-needed"], check=True)
                    return start()
            finally:
                os.close(owner)
        if monotonic() >= deadline:
            print("실행 중인 Skydive에 연결하지 못했습니다. 메뉴에서 종료 후 다시 여세요.", file=sys.stderr)
            return 1
        sleep(.15)
