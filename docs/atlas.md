# Atlas에서 Skydive 사용하기

Atlas의 **시뮬레이션** 역할은 선택한 Cargo 예제를 실행합니다. Skydive 예제는 사용자가 승인하면 실제 PC에서 앱을 조작할 수 있습니다.

## 라이브 제어

`workspace_live` 노드로 문서 형식을 지정하지 않고 목표를 요청할 수 있습니다. [예제](../examples/workspace_live.rs)의 JSON을 검토하세요. `sites`는 전용 브라우저의 시작 주소이며 `documents`는 새 파일 작성 허용 여부입니다.

자동 모드는 로컬 상단 바에서만 활성화합니다. Atlas에서는 기존처럼 수동 범위 승인을 사용합니다. Atlas 요청은 기존 창을 열람하거나 허용 목록에 등록할 수 없습니다. **영상 전송 승인하고 실행**을 누르면 실제 창 영상이 Google Gemini에 전송됩니다. Neon High와 Helium XHigh의 문서 작업도 같은 원칙을 따릅니다. Codex·Claude·Grok은 `workspace_live`와 `workspace_mission` 예제 JSON에 `"planner":"codex","frames":true`처럼 설정해야 연속 프레임을 받을 수 있습니다. `claude-personal`, `claude-team`, `grok`도 같은 방식입니다. 로컬 Qwen3-VL은 `"planner":"ollama-vl"`을 사용하세요. 승인 전에는 화면을 전송하지 않습니다. Muse Glimmer 1.5는 `"planner":"muse-glimmer-1.5"`로 지정합니다. 이전 `ollama` 텍스트 프로필은 실행 목록에서 제외됐습니다. 목표와 별도로 `context`를 지정할 수 있습니다.

## 여러 앱을 거치는 자율 작업

**workspace_mission** 예제를 선택하고 **시뮬레이션 → 로컬 실행**으로 검토 목록에 추가합니다. 예제는 기본적으로 첫 번째 Antigravity 프로필의 Gemini Helium XHigh를 요청합니다. 실제 실행은 Skydive에서 범위를 승인한 후에만 시작됩니다. 승인 후에는 모델이 공개 페이지와 창 영상을 확인해 다음 동작을 결정하고 새 문서와 PDF를 만듭니다. **results**로 과정과 완료 결과를 확인합니다.

이 노드의 로컬 실행은 요청을 등록합니다. 승인한 미션이 시작되면 선택한 모델의 사용량이 차감될 수 있습니다. Atlas가 노드에 배정한 에이전트와 미션을 수행하는 모델은 구분됩니다. 미션을 변경할 때는 [예제](../examples/workspace_mission.rs)의 JSON 범위만 검토하세요. 비밀이나 비공개 URL은 넣지 마세요.

## 첫 연결

1. [설치 안내](../README.md)에 따라 Skydive의 승인 창을 열고, 같은 컴퓨터에 Rust와 Cargo를 준비합니다.
2. Atlas에서 **프로젝트 추가**를 누르고 이 저장소의 `Cargo.toml`이 있는 폴더를 엽니다.
3. **example · capabilities**를 선택하고 **시뮬레이션 → 로컬 실행**으로 지원 명령을 확인합니다. `shared_status`에서 승인 창과의 연결 상태를 확인합니다.
4. `calculator_open`을 실행하고 승인 창에서 앱과 동작을 검토합니다. 승인 후 `results`에서 같은 요청 번호의 결과를 확인합니다. `pending`은 승인 대기 상태입니다.

터미널에서도 저장소 루트에서 같은 예제를 실행할 수 있습니다.

```sh
cargo run -p skydive-agent --example capabilities
cargo run -p skydive-agent --example shared_status
cargo run -p skydive-agent --example results
```

## 여러 에이전트에 배정하기

**작업 배정**에서 각 에이전트에 서로 다른 예제 노드를 배정합니다. **작업 요청**을 선택하면 Atlas가 해당 소스와 실행 결과를 선택한 모델에 전달합니다. 모델에 보낼 필요가 없으면 **로컬 실행**을 사용하세요.

| 담당 | 예제 노드 | 확인할 내용 |
|---|---|---|
| 계산기 | `calculator_open`, `calculator_inspect` | 계산기를 연 뒤 접근성 정보 확인 |
| 브라우저 | `browser_open`, `browser_inspect` | 로컬 테스트 페이지를 연 뒤 브라우저 상태 확인 |
| 편집기 | `editor_open` | 텍스트 편집기 열기 |
| 검토 | `shared_status`, `results` | 대기 건수와 Atlas 요청별 처리 결과 확인 |

여러 에이전트가 요청을 넣어도 승인 창은 한 번에 한 건씩 처리합니다. 앱 열기 결과를 확인한 뒤 같은 앱의 상태 조회를 요청하세요.

## 지시문 바꾸기

- `skydive_task_1`은 계산기 현재 값을 지우고 128 + 37을 계산합니다.
- `skydive_task_2`는 로컬 텍스트 파일을 새로 만들어 ‘Skydive 확인’을 입력합니다.
- `skydive_task_3`은 외부 예제 사이트 열기를 요청합니다. 브라우저를 로컬에서만 시험할 때는 `browser_open`을 쓰세요.

1. **개발** 역할로 예제 파일의 `TASK` 문자열만 바꾸도록 요청합니다. 지원하는 지시문을 줄바꿈 없이 1~1,000자의 표시 가능한 문자로 작성합니다.
2. 변경 내역에서 문자열 외에 실행 코드가 바뀌지 않았는지 확인하고 적용합니다. Cargo 예제 자체는 현재 사용자 권한으로 실행됩니다.
3. **시뮬레이션** 역할로 해당 노드를 실행합니다. 사용자가 Skydive에서 요청 내용을 확인하고 승인하거나 거절합니다.

지시문은 표준 입력으로 전달되지만 소스, 빌드 결과, Atlas 기록에 남을 수 있습니다. 개인정보와 비밀 키는 넣지 마세요. 같은 노드에 처리 중인 요청이 있으면 완료될 때까지 기다리거나 다른 작업 노드를 선택하세요.

### 커서 이름

Atlas가 Cargo 예제에 담당 계정 이름을 넘기지 않으므로 기본 커서는 `Atlas 1`, `Atlas 2`, `Atlas 3`으로 구분합니다. 에이전트별 이름을 쓰려면 TASK 앞에 `[Codex] 계산기에서 128+37 계산`처럼 짧은 표시명을 넣으세요. 같은 슬롯에 이미 다른 지시가 대기 중이면 먼저 검토해야 합니다.
