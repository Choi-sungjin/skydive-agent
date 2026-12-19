# Mac 시뮬레이션 실습 환경 설치

Apple Silicon Mac에서 공의 궤적을 계산하고, Skydive가 만든 기록을 Foxglove Studio로 재생하는 선택 기능입니다. **실제 로봇이나 구동기를 작동시키지 않습니다.** 실습에는 ROS, DDS, 기기 연결이나 장비 제어 권한이 필요하지 않습니다.

| 사용하려는 기능 | 준비할 항목 |
|---|---|
| MuJoCo 비행 실험 | 프로젝트 가상환경, MuJoCo, GLFW |
| Gazebo 비행 실험 | 위 구성과 Gazebo Physics 8의 DART 플러그인 및 로컬 실행 파일 |
| 궤적 기록 및 재생 | MCAP·Protobuf 패키지, 서명이 확인된 Foxglove Studio 1.87.0, Mac용 Skydive 도우미 |

Gazebo 경로에서는 DART가 위치를 계산하고 MuJoCo와 GLFW가 그 위치를 화면에 그립니다. 전체 Gazebo 데스크톱이나 ROS 서버는 설치하지 않습니다. 두 엔진 모두 이 프로젝트에 포함된 실습 장면을 씁니다.

## 1. 프로젝트 가상환경 준비

[기본 설치 안내](../README.md#mac에서-시작하기)의 macOS 26·Python 3.12 환경을 기준으로 합니다. Xcode 명령줄 도구, `uv`, 기본 GTK 빌드 의존성을 먼저 준비하세요. 아래 명령은 모두 저장소 최상위 폴더에서 실행합니다. 이미 만든 `.venv`는 재사용합니다.

```sh
test -x .venv/bin/python || uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-simulation.txt
uv pip check --python .venv/bin/python
./build-native
```

[시뮬레이션 의존성](../requirements-simulation.txt)은 검증한 직접 의존성의 버전을 고정합니다. 전체 하위 의존성을 고정한 잠금 파일은 아닙니다. 기본 설치가 끝났고 MuJoCo만 필요하면 두 번째 명령 대신 다음 명령을 사용할 수 있습니다.

```sh
uv pip install --python .venv/bin/python 'mujoco==3.17.0' 'glfw==2.11.1'
```

창을 열지 않고 MuJoCo의 실제 계산을 확인하려면 다음을 실행하세요. 기본 실험에서 100개 위치가 생성되고 처음보다 마지막 위치의 x 좌표가 커져야 합니다.

```sh
.venv/bin/python -B - <<'PY'
import mujoco
from skydive.physics_view import Physics
rows = Physics("mujoco").telemetry()
assert len(rows) == 100 and rows[-1]["x"] > rows[0]["x"]
print(mujoco.__version__, len(rows), rows[0], rows[-1])
PY
```

## 2. Gazebo Physics 8과 DART 추가

`micromamba`가 명령 검색 경로에 있어야 합니다. 별도 셸 초기화나 기본 환경 활성화는 필요하지 않습니다. 다음 명령은 conda-forge에서만 패키지를 받아 이 저장소의 `.build/gz-lab` 안에 캐시와 실행 환경을 둡니다. 처음 설치할 때만 환경을 만듭니다.

```sh
(
  set -eu
  export MAMBA_ROOT_PREFIX="$PWD/.build/gz-lab/cache"
  prefix="$PWD/.build/gz-lab/env"
  if [ ! -e "$prefix" ] && [ ! -L "$prefix" ]; then
    micromamba create -p "$prefix" -c conda-forge --override-channels \
      --no-rc -y libgz-physics8=8.5.1 dartsim-cpp=6.19.5 eigen=5.0.1
  fi
  .venv/bin/python -B -m skydive.gazebo_lab --build
  .venv/bin/python -B -m skydive.gazebo_lab
)
```

[빌드 모듈](../skydive/gazebo_lab.py)은 `clang++`로 `.build/gz-lab/runner`를 만들고, 중력과 지면 접촉을 계산합니다. 기본 출력의 `engine`은 `Gazebo Physics 8 / DART`, `samples`는 121입니다. 빌드가 성공하면 기존 프로젝트 전용 `runner`는 새 파일로 교체됩니다. 플러그인 경로가 바이너리에 들어가므로 저장소를 옮기면 다시 빌드하세요.

`gazebo_dependencies_missing`이면 `.build/gz-lab/env/lib/libgz-physics8-dartsim-plugin.dylib`가 있는지 확인하세요. `gazebo_not_installed`이면 플러그인과 실행 파일을 모두 확인합니다. Gazebo가 없을 때 다른 엔진의 결과를 대신 표시하지 않습니다.

## 3. Foxglove Studio 1.87.0 분리 설치

이 프로젝트의 [재생 어댑터](../skydive/foxglove_lab.py)는 **Foxglove Studio 1.87.0**을 전용 경로에서 실행합니다. 시험한 Foxglove 3.8.0의 새 프로필은 계정 로그인 단계에서 멈췄습니다. 이를 피하기 위해 계정이나 기존 앱을 변경하지 않고, 로컬 파일을 계정 없이 열 수 있는 이전 배포본을 따로 사용합니다. 구버전이므로 개인 기록이나 인터넷에서 받은 임의의 MCAP을 열지 마세요.

다음 코드는 [Foxglove 공식 Mac 배포본](https://get.foxglove.dev/desktop/v1.87.0/foxglove-studio-1.87.0-mac-universal.zip) 약 183MB를 사용자 전용 임시 폴더로 내려받습니다. SHA-256은 이 프로젝트에서 확인한 ZIP의 값입니다. 별도로 Apple 코드 서명, 개발사 식별자 `63ZWV795BK`, 번들 ID `dev.foxglove.studio`, 버전과 Gatekeeper 평가를 확인합니다. 확인이 실패하거나 같은 경로에 다른 파일이 있으면 설치하지 않습니다.

```sh
.venv/bin/python -B - <<'PY'
import hashlib
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile

url = "https://get.foxglove.dev/desktop/v1.87.0/foxglove-studio-1.87.0-mac-universal.zip"
expected = "86886b8febe8c6f9491f247ba5d6baf4d27b781df16a63a280671936fc5b3bf9"
base = Path.home() / "Applications" / "Skydive Agent"
dest = base / "Foxglove Studio.app"
if base.parent.is_symlink() or base.is_symlink() or os.path.lexists(dest):
    raise SystemExit("기존 경로는 변경하지 않습니다. 아래 설치 확인 단계로 이동하세요.")
base.mkdir(mode=0o700, parents=True, exist_ok=True)
if base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o022:
    raise SystemExit("설치 폴더의 소유자와 쓰기 권한을 확인하세요.")

with tempfile.TemporaryDirectory(prefix=".foxglove-install-", dir=base) as temp:
    work = Path(temp)
    archive = work / "studio.zip"
    subprocess.run(["/usr/bin/curl", "--fail", "--location", "--silent", "--show-error",
                    "--proto", "=https", "--proto-redir", "=https",
                    "--max-filesize", "190000000", "--output", archive, url], check=True)
    with archive.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != expected:
            raise SystemExit("ZIP 체크섬 불일치로 설치를 중단했습니다.")
    subprocess.run(["/usr/bin/ditto", "-x", "-k", archive, work / "package"], check=True)
    app = work / "package" / dest.name
    with (app / "Contents/Info.plist").open("rb") as source:
        info = plistlib.load(source)
    if (info.get("CFBundleIdentifier") != "dev.foxglove.studio"
            or info.get("CFBundleShortVersionString") != "1.87.0"
            or info.get("CFBundleExecutable") != "Foxglove Studio"):
        raise SystemExit("Foxglove Studio 배포본 또는 버전이 일치하지 않습니다.")
    rule = ('anchor apple generic and identifier "dev.foxglove.studio" '
            'and certificate leaf[subject.OU] = "63ZWV795BK"')
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "-R=" + rule, app], check=True)
    subprocess.run(["/usr/sbin/spctl", "--assess", "--type", "execute", "--verbose=4", app], check=True)
    subprocess.run(["/bin/mv", "-n", app, base], check=True)
    if app.exists() or not dest.is_dir():
        raise SystemExit("기존 설치와 충돌하여 복사하지 않았습니다.")
print("Foxglove Studio 1.87.0 설치 완료")
PY
```

임시 ZIP과 압축 해제 폴더는 위 코드가 끝날 때 정리됩니다. `sudo`, 기본 앱 변경, 격리 속성 제거, Gatekeeper 비활성화가 필요하지 않습니다. 기존 `/Applications/Foxglove.app`은 그대로 둡니다. 두 앱의 번들 ID가 같으므로 `open -a`나 MCAP 파일 더블클릭은 이 실습의 검증 수단으로 쓰지 마세요.

### 설치 확인

```sh
.venv/bin/python -B - <<'PY'
from skydive.foxglove_lab import installed, VERSION
if not installed():
    raise SystemExit("전용 경로, 서명, 번들 ID 또는 버전을 확인하세요.")
print("Foxglove Studio", VERSION)
PY
```

### 선택한 실습 창만 재생하기

아래 검사는 실제 Foxglove 창을 엽니다. 다른 앱의 액세스 권한을 자동으로 변경하지 않습니다. Mac의 **손쉬운 사용** 권한이 필요하며, 실시간 영상도 읽으려면 **화면 기록** 권한이 추가로 필요합니다. 명령은 모델에 연결하지 않고 기본 합성 궤적을 사용합니다.

```sh
.venv/bin/python -B - <<'PY'
from skydive.foxglove_lab import FoxgloveLab
lab = FoxgloveLab()
try:
    print(lab.start())
    lab.action("loop")
    playing = lab.action("play")
    assert playing["trajectory_visible"] and playing["progress_verified"]
    print("재생 중", playing["position"])
    print(lab.action("pause"))
finally:
    lab.close()
PY
```

성공하면 `Skydive-physics.mcap`이 열리고 Image 패널이 `/skydive/trajectory`를 표시합니다. `progress_verified`는 재생 중 두 번 읽은 타임라인 시각이 바뀌었다는 뜻입니다. 실제 실험값을 사용하려면 위 코드의 `lab.start()` 대신 `lab.start(samples=Physics("mujoco").telemetry())`를 쓰고 `from skydive.physics_view import Physics`를 추가하세요. Gazebo는 `Physics("gazebo").telemetry()`를 사용합니다.

실행할 때마다 임시 홈과 Electron 프로필을 만들고, 시작한 프로세스와 창의 ID를 확인합니다. 첫 실행의 둘러보기 안내는 `Maybe later`로 닫습니다. `close()`는 해당 프로세스 그룹과 임시 폴더만 정리합니다. `foxglove_start_failed`나 `foxglove_trajectory_unconfirmed`가 나오면 전용 버전, 손쉬운 사용 권한, 영문 재생 버튼과 Image 패널의 토픽을 확인하세요.

## 네트워크와 검증 범위

- 패키지 및 앱 다운로드에는 네트워크가 필요합니다. macOS의 서명 확인 과정에서도 네트워크를 사용할 수 있습니다.
- Foxglove 실행 옵션은 Chromium의 백그라운드 네트워크·업데이트·DNS 조회를 제한합니다. OS 방화벽이나 완전한 네트워크 격리를 제공하지 않습니다. 실습에는 로컬 합성 데이터만 사용하세요.
- 에이전트에 화면 작업을 맡기면 선택한 프로필에 따라 실습 창의 영상과 사용자 지시가 외부 모델로 전송되고 사용량이 차감될 수 있습니다. 위의 직접 검증 명령에는 모델 호출이 없습니다.

창이나 모델을 열지 않는 회귀 검사는 다음과 같습니다. `skipped`로 표시된 테스트는 해당 선택 기능의 실행을 검증한 것으로 세지 마세요.

```sh
.venv/bin/python -B -m unittest discover -s tests -p test_physics.py -v
.venv/bin/python -B -m unittest discover -s tests -p test_gazebo_lab.py -v
.venv/bin/python -B -m unittest discover -s tests -p test_foxglove_lab.py -v
```
