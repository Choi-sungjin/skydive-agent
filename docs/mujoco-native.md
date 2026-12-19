# macOS에서 공식 MuJoCo 뷰어 제어하기

Skydive는 [MuJoCo의 공식 Python 뷰어](https://mujoco.readthedocs.io/en/stable/python.html#passive-viewer)를 `mjpython`으로 실행합니다. MuJoCo의 기본 Simulate 창과 양쪽 설정 패널이 표시됩니다. 실험에 쓰는 모델은 Google DeepMind가 배포한 [MuJoCo 3.17.0 Humanoid](https://github.com/google-deepmind/mujoco/blob/3.17.0/model/humanoid/humanoid.xml)입니다. 원본 MJCF와 21개 가상 구동부를 그대로 사용합니다. 물리 장비, ROS 또는 실제 로봇에는 연결하지 않습니다.

## 준비

Apple Silicon Mac의 저장소 최상위 폴더에서 실행하세요. [기본 설치](../README.md#mac에서-시작하기)를 마치고 Python 3.12 가상환경과 Xcode 명령줄 도구가 준비되어 있어야 합니다.

```sh
uv pip install --python .venv/bin/python -r requirements-simulation.txt
./build-native
.venv/bin/python -B -m skydive.mujoco_native --prepare
.venv/bin/python -B -m unittest discover -s tests -p test_mujoco_native.py -v
```

`--prepare`는 처음 한 번 [공식 릴리스의 XML](https://raw.githubusercontent.com/google-deepmind/mujoco/3.17.0/model/humanoid/humanoid.xml)을 내려받고 SHA-256을 확인한 뒤 `.build/mujoco-native/humanoid.xml`에 둡니다. 이 파일은 Apache License 2.0에 따라 공개된 원문이며 저작권 고지가 포함되어 있습니다. 고정한 체크섬은 `acc9167550bf20580717a551467e6e8d0d03d1916d24bbe4b734ce11afb99406`입니다. 이미 파일이 있으면 내용을 검증하고 그대로 둡니다. 뷰어 시작 시에는 다운로드하지 않습니다.

뷰어 창 크기와 포커스 제어에는 macOS **손쉬운 사용** 권한이 필요합니다. 모델이 창 영상을 판단하는 경우 **화면 기록** 권한도 필요합니다. Skydive는 시스템 권한이나 개인 앱의 설정을 변경하지 않습니다. 계정을 사용하는 모델에 작업을 맡기면 승인한 창의 영상과 지시가 외부로 전송되고 사용량이 차감될 수 있습니다.

## 모델 호출 없이 직접 확인하기

다음 예제는 실제 뷰어를 열고, 한 발로 선 자세에서 중력에 따라 움직이는 몸통의 위치를 측정합니다. 이 과정에서 화면을 녹화하거나 모델에 정보를 보내지 않습니다.

```sh
.venv/bin/python -B - <<'PY'
from time import sleep
from skydive.mujoco_native import MuJoCoNative

lab = MuJoCoNative()
try:
    print(lab.start(pose="one_leg"))
    print(lab.action("joints_on"))
    print(lab.action("play"))
    sleep(2)
    paused = lab.action("pause")
    rows = lab.telemetry()
    assert rows[0]["t"] == 0 and rows[-1]["t"] == paused["time"]
    assert rows[-1]["z"] < rows[0]["z"]
    print(len(rows), rows[0], rows[-1])
    print(lab.action("top"))
    print(lab.action("reset"))
finally:
    print(lab.close())
PY
```

`start()`는 기본적으로 `squat` 또는 `one_leg` 중 하나를 무작위로 골라 일시정지한 상태로 엽니다. 재현할 때는 위처럼 `pose`를 지정하세요. `status()`의 `pose`는 선택한 초기 자세입니다. 현재 관절 위치가 초기 자세와 일치하는지는 `at_keyframe`에서 확인합니다.

| 호출 | 동작 및 확인할 결과 |
|---|---|
| `action("play")`, `action("pause")` | 시뮬레이션을 재개하거나 정지한 뒤 두 번 읽은 MuJoCo 시계가 진행하거나 멈췄는지 확인합니다. |
| `action("reset")` | 선택한 초기 자세로 돌아가며 `time`이 0이 되고 `run_id`가 증가합니다. |
| `action("stand")`, `squat`, `one_leg`, `prone`, `supine` | 기본 자세, 쪼그리기, 왼발로 서기, 엎드리기, 바로 눕기를 선택합니다. 자세를 바꾸면 새 측정이 시작되고 일시정지합니다. |
| `action("side")`, `back`, `top` | 원본 모델의 옆·뒤 추적 카메라 또는 위에서 내려다보는 자유 카메라를 선택합니다. |
| `action("joints_on")`, `joints_off`, `contacts_on`, `contacts_off` | 공식 뷰어의 관절 표시 또는 접촉점과 접촉력 표시를 변경하고 표시 설정을 재확인합니다. 접촉이 없는 동안에는 접촉점이 보이지 않을 수 있습니다. |
| `action("slower")`, `action("faster")` | 물리 시간의 진행 배율을 절반 또는 두 배로 조정합니다. 범위는 0.125~4배입니다. |
| `focus()`, `window()` | 시작한 프로세스에 속한 창만 앞으로 가져오거나 해당 창의 식별 정보를 반환합니다. |

## 기록과 실행 범위

- `telemetry()`는 해당 실행에서 실제로 읽은 몸통의 시간 `t`와 위치 `x, y, z`를 초·미터 단위의 사전 목록으로 반환합니다. 메모리에는 최신 601개까지 남습니다. 초기 일시정지 상태에서는 한 개만 있으므로 [Foxglove 재생](simulation-setup.md)에 쓸 때는 먼저 약 2초간 실행한 뒤 멈추고 기록을 가져오세요. 자세 변경과 리셋은 이전 구간을 비웁니다.
- Python 측에서 `mj_step`으로 물리 상태를 진행하고 공식 뷰어가 렌더링합니다. 명령이 없을 때 동기화 목표는 재생 중 초당 30회, 일시정지 중 초당 10회입니다. 이 값은 화면 재생률이나 모델 응답 속도를 보장하지 않습니다.
- 앱은 가상환경이 제공하는 `org.mujoco.mjpython`을 새 프로세스 그룹과 임시 홈에서 실행합니다. 제어는 이름이 고정된 명령만 전용 파이프로 전달합니다. 다른 MuJoCo 창을 인수하지 않으며 전역 키 입력도 보내지 않습니다. 임시 홈은 운영체제 수준의 보안 샌드박스가 아닙니다.
- `mujoco_owner_changed`는 프로세스 또는 창의 식별 정보가 달라졌음을 뜻합니다. `mujoco_cg_window_unavailable`은 원래 창을 찾지 못한 경우이고, `mujoco_ax_windows_unavailable`과 `mujoco_ax_window_unmatched`는 손쉬운 사용 창 목록 또는 크기·위치 확인에 실패한 경우입니다. 이때 다른 창으로 전환하지 않습니다. 실행한 창이 닫히거나 대체되었다면 세션을 종료하고 새 실험으로 시작하세요. `mjpython_unavailable`은 설치한 Python과 MuJoCo 버전 및 `.venv/bin/mjpython`을, `mujoco_model_unavailable`은 모델 경로와 체크섬을 확인하세요.
