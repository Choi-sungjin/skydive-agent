# Skydive Agent

**An independent, local desktop controller for agents.** Use MCP, one-shot JSON, a CLI, or AtlasCargo. Multiple agents can propose work to one review queue. The active agent's short name follows a separate pointer. macOS app control uses Accessibility, the dedicated browser uses Playwright, and Gemini Helium XHigh can receive actual MP4 segments from approved windows. Local-only observation is also available. See the [English integration guide](docs/protocol.md).

여러 에이전트가 한 컴퓨터에서 함께 작업할 수 있는 오픈소스 프로젝트입니다. **MCP 또는 표준 입출력으로 JSON을 주고받는 에이전트**는 공급자별 플러그인 없이 연결할 수 있습니다. 기본 명령은 기기에서 처리합니다. 별도 모델 계정은 선택 사항입니다. OpenAI의 공식 앱이나 모델을 포함하지 않으며 해당 앱이 없어도 실행됩니다.

## Helium 라이브

**목표만 적고 사용할 창을 고릅니다.** 모델이 영상에 보이는 상태를 바탕으로 다음 앱과 동작을 결정합니다. 문서 생성, 계산기, 로컬 실습 등 특정 단계를 거칠 필요가 없습니다.

1. **Helium 라이브**를 누르고 한국어로 할 일을 입력합니다. 실제 Gemini Helium XHigh 프로필을 선택합니다.
2. **창 목록 불러오기**로 Mac에 열려 있는 창을 고릅니다. **창 확인**으로 해당 창을 앞으로 가져올 수 있습니다. 같은 앱의 창도 번호로 구분합니다. 최대 6개를 직접 선택할 수 있습니다.
3. 필요한 경우 전용 브라우저와 시작 주소를 지정합니다. 새 텍스트·PDF가 필요하면 문서 작성 권한도 켭니다. 기존 창만 선택하고 브라우저를 꺼도 됩니다.
4. **검토 목록에 추가** 후 대상과 전송 범위를 읽고 **영상 전송 승인하고 실행**을 누릅니다.

**개인정보 주의** · 승인한 창의 실제 화면이 Google Gemini로 전송됩니다. 같은 창에서 다른 탭으로 바꾸면 그 내용도 보일 수 있습니다. 비밀과 개인정보가 없는 창만 선택하고, 다른 일을 시작하기 전에 중지하세요. 사용량이 차감될 수 있습니다.

ScreenCaptureKit으로 한 창을 연속 수집하고 최신 3초를 1024×640, 초당 6프레임, 무음 H.264 MP4로 묶습니다. 각 판단에 창 영상 자체를 첨부합니다. 라이브 모드에서 모델은 앱 이름과 조작 위치·종류도 받지만, 화면 문구와 버튼 이름을 대신 읽어 주는 OCR이나 로컬 영상 요약은 사용하지 않습니다. 한 번에 하나의 영상 구간을 전송하고 응답을 기다리므로 동작 사이에 지연이 있습니다. [실측 기록](docs/helium-direct.json)

- 모델이 앱 전환, 링크 이동, 버튼 누르기, 스크롤, 빈 입력란 작성, 다시 관찰하기와 종료를 결정합니다. 3~32단계로 제한을 설정하며 기본값은 18단계입니다.
- 전용 브라우저는 승인한 HTTPS 주소에서 출발해 같은 호스트 링크를 따라갑니다. 기존 앱은 macOS 접근성 API가 노출하는 허용 컨트롤만 조작합니다. 임의 위치를 무조건 클릭하거나 모든 웹사이트에서 로그인·결제·파일 전송을 실행할 수는 없습니다.
- 한국어 입력에는 Mac 기본 Quartz 입력기를 우선 사용합니다. 조합하는 동안에는 글자와 커서를 건드리지 않고, 입력이 확정된 후에도 분리된 자모가 남으면 한글 음절로 조합합니다.

터미널에서는 다음처럼 요청합니다. 창을 직접 고르는 권한은 Mac의 로컬 검토 창에만 있습니다.

```sh
printf '%s' '사이트에서 About을 찾아 초보자를 위한 핵심 내용을 한국어로 알려 줘.' | ./run-agent live \
  --site https://www.python.org/ --planner gemini-helium-xhigh
```

## 문서 작업

**문서 작업**에서 목표, 실행 모델, 읽을 공개 주소와 결과물 형식을 선택합니다. [실제 MP4로 문서를 만든 실행 기록](docs/helium-mp4-mission.json)을 확인할 수 있습니다. **검토 목록에 추가 → 범위 승인하고 실행**을 누르면 선택한 모델이 실제 앱 상태와 영상 분석 결과를 바탕으로 다음 동작을 결정합니다. 한 번의 승인은 이 작업에 지정한 사이트와 새 문서에만 적용됩니다.

- **웹 조사** — 공개 HTTPS 주소를 최대 3개까지 지정합니다. 에이전트는 전용 브라우저에서 자료를 읽고, 문서를 작성한 뒤 원문으로 돌아가 대조할 수 있습니다.
- **문서 작업** — TextEdit에서 새 텍스트 문서를 열고, Preview에서 PDF를 확인하며, Finder에서 결과 파일을 선택합니다. 내용과 앱의 문서 경로가 일치하는지 검증합니다. “한 페이지”를 요청하면 PDF를 생성하기 전과 후에 쪽수를 검사합니다.
- **영상 실습** — 선택하면 로컬 페이지에서 서로 다른 시점에 나타나는 두 숫자를 동영상으로 판독하고 입력합니다. 고정 정답은 없으며 두 값을 모두 관찰해야 합니다.
- **제어** — 모델은 최대 16회 결정을 내립니다. 실행 창에는 요청자, 실제 모델, 현재 앱, 처리 단계, 분석한 영상 구간 수와 검증한 결과가 표시됩니다. 창의 중지 버튼 또는 등록된 전역 단축키로 중단할 수 있습니다.

직접 영상 전송을 추가하기 전의 [Gemini Helium XHigh 실행 기록](docs/helium-run.json)에서 Python과 Rust 공개 페이지 비교, 영상 실습, 문서 작성, 브라우저 재방문, PDF 및 Finder 검증까지 10단계를 확인했습니다. [다른 프로필로 다시 실행](docs/helium-repeat.json)해 새로운 숫자로도 통과했습니다. [재현 방법과 한계](docs/verification.md)

## Mac에서 시작하기

Apple Silicon과 macOS 26, Python 3.12에서 검증했습니다. Xcode 명령줄 도구와 Homebrew를 준비하세요. 아래 명령은 이 저장소를 새로 설치할 때 사용합니다.

```sh
git clone https://github.com/Choi-sungjin/skydive-agent.git
cd skydive-agent
brew install gtk+3 gobject-introspection cairo pkg-config ffmpeg uv
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
./build-native
./Skydive.command
```

Helium 모드에는 FFmpeg와 로그인한 Antigravity CLI(`agy`)가 필요합니다. Atlas의 첫 번째 또는 두 번째 Google 프로필에서 Helium XHigh를 선택할 수 있어야 합니다. Mac의 **화면 기록** 및 **손쉬운 사용** 권한을 확인하세요. 모델 설정을 확인할 수 없으면 다른 모델로 바꾸지 않고 중지합니다.

브라우저는 설치된 Chrome 또는 Chromium을 사용합니다. 둘 다 없을 때는 `.venv/bin/python -m playwright install chromium`으로 전용 브라우저를 준비하세요. Mac에서 버튼을 읽고 누르려면 실행 환경의 **손쉬운 사용** 권한이 필요합니다. 권한 설정은 사용자가 직접 관리합니다.

1. **로컬 명령**을 선택한 뒤 `계산기에서 128+37 계산`을 입력합니다.
2. **명령 확인**을 눌러 계산기 현재 값이 지워진다는 안내를 확인하고 **확인하고 실행**을 누릅니다.
3. 이름표가 붙은 포인터가 계산기 버튼을 차례로 누릅니다. 작업 창에서 계산기 표시값 **165**를 확인합니다.
4. `브라우저 열기`로 연습 페이지를 엽니다. `브라우저 1번 입력 반가워요`를 실행하고 바뀐 번호를 확인한 뒤 `브라우저 1번 누르기`를 실행합니다.

| 입력 예시 | 실행 범위 |
|---|---|
| `계산기 화면 읽기` | 접근성 요소의 번호, 이름, 동작을 확인합니다. 창이 바뀌면 기존 번호를 다시 검증합니다. |
| `텍스트 편집기 새 문서에 Skydive 확인 입력` | 사용자 전용 폴더에 새 텍스트 파일을 만들고 TextEdit로 엽니다. |
| `브라우저에서 https://example.com 열기` | 임시 프로필에서 공개 HTTPS 문서를 읽습니다. 외부 페이지 스크립트, 로그인과 폼 전송은 제한됩니다. |
| `계산기 창 영상 분석` | 선택 창의 3초 영상에 대한 로컬 모델의 설명을 받습니다. 아래의 영상 설치가 필요합니다. |

Mac 어댑터는 계산기, TextEdit, Finder, Safari, Chrome, VS Code, FreeCAD, Bambu Studio, 미리보기, 메모, Pages, Keynote, Numbers를 대상으로 합니다. 실제 조작 범위는 앱이 제공하는 접근성 버튼과 빈 입력란에 따라 달라집니다. 전용 브라우저는 별도로 실행됩니다. 호스트에서 임의 셸이나 전역 키 입력 명령을 받지 않습니다.

## 자율 작업 요청 예시

검토 창을 열어 둡니다. 문서 작업에서도 Helium XHigh를 선택하면 실제 작업 창 영상이 전송됩니다. 다른 모델에는 기기에서 추출한 정보가 전달됩니다. 터미널, MCP, Atlas 모두 같은 승인 창을 사용합니다.

```sh
printf '%s' '두 사이트를 비교하고 Python과 Rust의 특징을 한 페이지로 정리한 뒤 PDF를 Finder에서 선택해 줘.' | ./run-agent mission \
  --planner gemini-helium-xhigh \
  --source https://www.python.org/about/ --source https://rust-lang.org/ \
  --require Python --require Rust
```

`--motion-test`를 추가하면 영상 실습을 함께 실행합니다. 결과 위치는 작업 창의 **결과 폴더** 버튼 또는 `~/.local/share/skydive-agent/missions/`입니다. 생성한 파일만 다시 열 수 있으며 기존 사용자 파일은 수정하지 않습니다. 공개 페이지의 정적 자료와 새 문서를 다루는 범위에서 작동합니다. 로그인이나 결제, 메시지 전송, 임의 앱의 모든 화면 조작은 지원하지 않습니다.

## 원하는 에이전트로 연결하기

**MCP** 설정은 `./run-agent config`로 출력합니다. 실행 파일 절대경로와 인자 `mcp`를 클라이언트에 등록하세요. **AtlasCargo**는 `./run-agent register-atlas` 후 이 폴더의 Cargo 프로젝트를 열면 됩니다. [Atlas 다중 에이전트 예제](docs/atlas.md)를 참고하세요.

```sh
./run-agent status
./run-agent capabilities
./run-agent control calculator inspect --agent planner
printf '%s' '계산기에서 128+37 계산' | ./run-agent task --agent worker
printf '%s' '{"name":"skydive_control","arguments":{"app":"browser","action":"open","agent":"reader"}}' | ./run-agent json
```

접수 응답에서 받은 `request_id`로 `./run-agent result "$REQUEST_ID"`를 호출합니다. `pending`은 승인 대기입니다. 실행 여부는 `request.state`에서 확인합니다. 취소하려면 `./run-agent cancel "$REQUEST_ID"`를 사용합니다. 도구 입력과 응답 예시는 [프로토콜 문서](docs/protocol.md)에 있습니다.

**내장 요청 메뉴**에서는 Codex, Claude 개인·팀, Antigravity 두 프로필, Gemini Helium XHigh 두 프로필, Grok, Ollama를 선택할 수 있습니다. 모델에 요청하면 입력 문장을 해당 CLI 또는 로컬 모델에 전달하고, 돌아온 구조화된 작업을 다시 검토합니다. 모델은 기존 로그인과 사용량을 이용합니다. 계정 설정은 [연결 가이드](docs/protocol.md#optional-planners)를 참고하세요.

커서에는 `Codex`, `Claude 1`, `Gemini 2`, `Grok`, `Ollama`, `Atlas 1`처럼 최대 8자만 표시합니다. 전체 요청자 이름은 작업 창에 남깁니다. 앱이 포인터를 그리는 동안 사용자의 물리 마우스 위치는 바뀌지 않습니다.

## 음성과 영상

- **음성 입력**을 직접 눌렀을 때만 최대 6초간 Mac의 한국어 기기 내 음성 인식을 사용합니다. 마이크 및 음성 인식 권한과 기기 내 지원이 필요합니다. 받아쓴 문장을 확인한 뒤 별도로 모델 요청 버튼을 누릅니다. 화면에 STT와 답변 담당을 구분해 표시합니다.
- **영상 시작**은 선택한 앱의 보이는 창 하나에 ScreenCaptureKit 스트림을 엽니다. 화면 기록 권한이 필요합니다. 오디오를 제외한 384×256, 초당 4프레임 영상을 최근 12프레임 단위로 로컬 영상 모델에 넣습니다. 처리 중에도 수집을 계속하고 이전 구간은 메모리에서 덮어씁니다. 분석이 느리면 일부 구간이 생략될 수 있습니다.
- **영상 중지**로 캡처를 끝냅니다. 원본 영상은 디스크에 저장하지 않습니다. MCP의 `skydive_video`는 창 하나를 3초 동안만 분석하고 승인된 요청자에게 설명을 돌려줍니다. 영상 설명은 추정이며 자동 실행이나 성공 판정에 사용하지 않습니다.

아래 로컬 모델은 독립적인 기기 내 영상 분석이나 Helium 이외 모델의 문서 작업에 필요합니다. Helium 라이브는 이 모델을 사용하지 않습니다. 다음 명령으로 가중치를 한 번 내려받습니다. 추론 중에는 로컬 캐시만 사용합니다.

```sh
uv pip install --python .venv/bin/python -r requirements-video.txt
.venv/bin/hf download HuggingFaceTB/SmolVLM2-500M-Video-Instruct --include '*.json' '*.safetensors'
```

라이브나 문서 작업을 시작하면 별도의 로컬 영상 분석은 중지됩니다. Helium 모드는 모델에 실제 MP4 영상을 보내며, 명령을 전달하는 클라이언트와 제공자의 데이터 처리 정책이 적용됩니다.

## 확인과 중지

요청의 앱·버튼·입력값과 결과를 받을 주체를 확인하세요. 외부 공급자나 Atlas 팀에 결과를 전달할 수 있습니다. **중지**, 창에 포커스가 있을 때 **Esc**, 또는 제목 표시줄에 등록이 표시된 경우 다른 앱에서도 **Ctrl+Shift+F12**를 누르면 새 동작과 대기 요청을 차단합니다. 이미 수행한 클릭·파일 생성은 되돌아가지 않습니다. 진행 중인 단일 동작이나 모델 요청은 끝날 수 있습니다.

[검증 결과와 재현 방법](docs/verification.md) · [권한과 개인정보](SECURITY.md) · [MIT 라이선스](LICENSE)

별도 설치하는 앱, 모델 가중치와 라이브러리에는 각각의 라이선스와 이용 조건이 적용됩니다.
