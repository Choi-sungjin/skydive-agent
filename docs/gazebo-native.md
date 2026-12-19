# macOS에서 Gazebo Sim 실행하기

[GazeboNative](../skydive/gazebo_native.py)는 Gazebo Sim 8.16.0의 서버와 Qt 창을 각각 실행합니다. 창의 3D 장면은 OGRE 2가 Metal로 그립니다. Gazebo에 포함된 `pendulum_links.sdf`와 기본 `gui.config`를 그대로 사용합니다. 창에서 이중 진자와 엔티티 트리, 재생 버튼을 확인할 수 있습니다.

Apple Silicon Mac에서 검증했습니다. [Gazebo의 macOS 안내](https://gazebosim.org/docs/harmonic/install_osx/)와 [서버 및 GUI 실행 안내](https://gazebosim.org/docs/harmonic/getstarted/)에 따라 두 프로세스를 분리합니다. 이 프로젝트는 [conda-forge의 Gazebo Sim 패키지](https://github.com/conda-forge/gz-sim-feedstock)를 저장소 안에 설치합니다.

## 설치

프로젝트의 `.venv`와 `micromamba`가 필요합니다. 저장소 루트에서 실행하세요. 이 Mac에서 처음 설치할 때 다운로드한 패키지는 약 582MB였습니다. 실행 환경과 캐시를 위해 디스크에 4GB 정도 여유 공간을 권장합니다. 시스템 Python, Homebrew와 사용자 기본 conda 환경은 변경하지 않습니다.

```sh
(
  set -eu
  base="$PWD/.build/gz-real"
  mkdir -p "$base/cache"
  if [ -x "$PWD/.build/gz-lab/bin/micromamba" ]; then
    mamba="$PWD/.build/gz-lab/bin/micromamba"
  else
    mamba="$(command -v micromamba)"
  fi
  export HOME="$base/cache" MAMBA_ROOT_PREFIX="$base/cache"
  export CONDA_PKGS_DIRS="$base/cache/pkgs"
  if [ ! -e "$base/env" ] && [ ! -L "$base/env" ]; then
    "$mamba" create -p "$base/env" -c conda-forge --override-channels --no-rc -y \
      'gz-sim8=8.16.0' 'gz-transport13-python=13.7.1' \
      'gz-msgs10-python=10.4.0' 'python=3.13'
  fi
  .venv/bin/python -B -c 'from skydive.gazebo_native import installed; assert installed(), "gazebo_unavailable"'
)
```

`installed()`는 실행 파일과 기본 월드 및 GUI 설정의 SHA-256을 검사합니다. 다른 버전의 파일이나 수정한 월드는 자동으로 열리지 않습니다. macOS에서 창을 식별하고 영상을 읽으려면 실행 주체에 화면 기록 권한이 필요하며, 창을 앞으로 가져오려면 손쉬운 사용 권한이 필요합니다.

## 직접 확인

아래 명령은 실제 Gazebo 창을 띄워서 서버와 통신합니다. 모델에 영상이나 명령을 전송하지 않습니다. 진자가 움직인 다음 일시 정지, 100단계 진행, 초기화, 재생을 확인하고 이 세션에서 만든 프로세스만 닫습니다.

```sh
.venv/bin/python -B - <<'PY'
from skydive.gazebo_native import GazeboNative
app = GazeboNative()
try:
    print(app.start())
    print(app.focus())
    rows = app.samples
    assert rows[-1]["t"] - rows[0]["t"] >= 1.0
    print(len(rows), rows[0], rows[-1])
    paused = app.action("pause")
    stepped = app.action("step")
    assert stepped["iterations"] == paused["iterations"] + 100
    assert app.action("reset")["time"] == 0
    print(app.action("play"))
finally:
    app.close()
PY
```

- `start()`는 GUI 카메라 메시지와 시뮬레이션 시간 기준 1초 이상의 연속 위치 기록을 기다립니다. 첫 실행은 플러그인과 셰이더 준비에 시간이 걸립니다.
- `samples`는 `/world/double_pendulum/dynamic_pose/info`의 `lower_link` 위치를 최대 601개까지 보관합니다. `t`는 시뮬레이션 시간(초), `x`, `y`, `z`는 미터입니다. 일시 정지 중 중복 시각은 제외하며 초기화하면 기록이 다시 시작됩니다. Foxglove로 보낼 때 진자가 움직이는 YZ 평면을 사용합니다.
- `action()`은 `/world/double_pendulum/control`의 성공 응답을 받은 뒤 `/world/double_pendulum/stats`를 두 번 확인합니다. `step`은 100단계(0.1초)를 진행하고 멈춥니다. `reset`은 시각과 반복 횟수를 0으로 되돌리고 멈춥니다.
- 실행마다 임시 홈, 별도 Gazebo 파티션, 두 개의 임시 UDP 검색 포트를 씁니다. `GZ_IP=127.0.0.1`로 검색 인터페이스를 루프백에 고정합니다. macOS `sandbox-exec`는 외부 IP 송신을 기본 차단하며 로컬 통신과 검색용 UDP 포트 두 개만 허용합니다. UDP 예외는 포트 기준이므로 신뢰하는 기본 구성만 사용하세요.
- 창 식별은 직접 시작한 GUI의 프로세스와 최초 창 번호를 기준으로 합니다. 해당 창을 닫거나 최소화하면 다른 창으로 전환하지 않습니다. `gazebo_window_unavailable`이면 창 표시 상태와 권한을, `gazebo_start_timeout`이면 실행 환경과 Metal 지원을 확인하세요.

창을 열지 않고 회귀 테스트만 하려면 `.venv/bin/python -B -m unittest discover -s tests -p 'test_gazebo_native.py'`를 실행하세요.
