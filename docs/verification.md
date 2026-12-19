# 동작 검증

Apple Silicon Mac에서 로컬 작업 창과 실제 앱을 사용했습니다. 결과는 이 시험 환경에서 확인한 범위입니다.

## 자율 작업 실측

2026년 12월 19일 Apple Silicon Mac에서 사용자 검토 창과 테스트 전용 대기열을 사용했습니다. 실기 시험에 기존 로그인과 서비스 사용량이 필요합니다. 개별 계정 식별 정보, 창의 원본 영상, 모델 대화와 로컬 경로는 저장소에 포함하지 않습니다.

### Gemini Helium XHigh

첫 번째 프로필에서는 9회 결정으로 한 사이트를 읽고 문서와 PDF를 만들었습니다. 처음에 모델은 실제 2쪽인 결과를 1쪽이라고 보고했습니다. 이 문제를 발견한 뒤 한 페이지 요청을 문서 생성 전에 검사하도록 변경하고 PDFKit으로 실제 쪽수를 다시 검사하도록 보완했습니다.

두 번째 프로필에서 실행한 [개인 경로를 뺀 시험 기록](helium-run.json)은 **160초, 모델 결정 10회, 영상 8구간**입니다. 하나의 ACP 세션에서 모델 계열 `gemini-helium`과 사고 수준 `xhigh`를 확인했습니다. 테스트는 정해진 목표와 허용 범위를 검토 창에서 한 번 승인했습니다. 이후 개별 행동의 순서는 모델이 고릅니다.

1. 전용 Chrome에서 Python과 Rust 공개 사이트를 각각 열고 읽었습니다.
2. 새 로컬 화면에서 A와 B가 서로 다른 시점에 나타났습니다. 텍스트 요소로 정답이 제공되지 않는 캔버스입니다. 12프레임 구간의 1·4·8·12번째 시점에서 A=37, B=29, B=29, A=37을 확인했습니다.
3. 모델이 3729를 입력하고 Verify를 눌렀습니다. 페이지에서 확인 상태로 전환됐습니다.
4. TextEdit용 비교 문서를 생성하고, 브라우저로 돌아가 원문을 다시 읽은 뒤, 같은 내용으로 PDF를 생성해 Preview에서 열었습니다.
5. Finder에서 해당 파일을 선택하고 로컬 파일 내용, 앱의 실제 문서 경로, PDF 본문과 쪽수, Finder 선택 항목을 검증했습니다. 최종 PDF는 A4 1쪽이었습니다.

최종 빌드에서 첫 번째 프로필로 [같은 시나리오를 재시험](helium-repeat.json)했습니다. 새 브라우저에서 다른 숫자(A=17, B=98)가 나타났고 1798로 통과했습니다. Python → Rust → 영상 실습 → TextEdit → Python 재방문 → Preview → Finder 순서로 확인했습니다. 이번에는 **145.2초, 모델 결정 10회, 영상 8구간, PDF 1쪽**이었습니다. 파일 경로와 출력 본문은 공개 기록에서 제외했습니다.

원본 영상은 선택한 작업 창에서만 수집합니다. 로컬 SmolVLM2가 연속된 영상 구간을 처리하고 Apple Vision이 시간별 문자 근거를 보완합니다. Gemini는 이 분석 결과, 도구 결과와 공개 문서를 바탕으로 다음 동작을 지시했습니다. Gemini에 원본 영상 바이트를 전달하는 구조는 아닙니다. 프레임 번호 차이는 모델 추론 중 생략된 구간을 보여 줍니다.

### 여러 모델의 앱 전환

별도 시험에서는 각 프로필이 example.com을 읽고 TextEdit 또는 PDF 문서를 새로 만든 뒤 Finder에서 선택하고 완료를 결정했습니다. 아래 각 행의 최종 성공 실행은 4번의 결정과 2번의 창 영상 분석을 포함합니다.

| 실제 호출한 경로 | 브라우저 다음에 확인한 앱 | 결과 |
|---|---|---|
| Gemini Helium XHigh 1 | TextEdit → Finder | 통과 |
| Codex | Preview → Finder | 통과 |
| Claude 개인 | TextEdit → Finder | 통과 |
| Claude 팀 | Preview → Finder | 통과 |
| Grok | TextEdit → Finder | 통과 |
| Ollama · qwen2.5:1.5b | Preview → Finder | 보완 후 통과 |

Ollama는 처음에는 Finder 선택 대신 문서를 다시 열려고 잘못된 인자를 생성했고, 다음 시험에서는 같은 페이지를 반복해서 읽었습니다. 로컬 소형 모델에 한해 현재 단계에서 사용할 수 있는 JSON 형식과 아직 완료되지 않은 동작을 제공한 뒤 통과했습니다. 이 시험은 작업 경로와 파일 생성 여부를 확인합니다. 생성된 글의 모든 사실과 문장 품질까지 보장하지 않습니다.

### 실행 단축키와 중지

AtlasCargo에서 예제 12개와 공통 라이브러리 1개를 인식했습니다. `workspace_mission`의 접수와 실행 전 대기, MCP 미션의 별도 접수와 철회를 독립된 대기열에서 검사했습니다. 전역 단축키는 첫 등록, 중복 등록 거부, 부모 종료 시 해제와 재등록을 확인했습니다. 물리 키 입력에 의한 중지는 별도 실측하지 않았습니다.

### 자율 작업 시험을 다시 실행하기

다음 명령은 실제 서비스에 요청을 보내고 공개 페이지를 열며, 시험 전용 문서와 PDF를 로컬에 생성합니다. 화면 기록과 손쉬운 사용 권한, 로컬 영상 모델, 로그인과 사용량이 필요합니다. 테스트용 창과 파일을 사용하세요.

```sh
.venv/bin/python tests/live_mission.py --live-helium 2
.venv/bin/python tests/live_desktops.py --live gemini-helium-xhigh codex claude-personal claude-team grok ollama
```

## 이전 단일 동작 시험

각 경로를 순차 호출해 서로 다른 계산 요청을 보냈습니다. 모델이 반환한 구조화된 명령이 미리 정한 계산과 정확히 같을 때만 격리한 시험 대기열에 넣었습니다. 계산기 접근성 버튼을 실제로 누른 뒤 표시값, 이름표와 요청별 결과를 확인했습니다.

| 호출 경로 | 포인터 | 계산기 표시값 |
|---|---|---|
| Codex | Codex | 21 + 4 = 25 |
| Claude 개인 | Claude 1 | 22 + 5 = 27 |
| Claude 팀 | Claude 2 | 23 + 6 = 29 |
| Antigravity 1 | Gemini 1 | 24 + 7 = 31 |
| Antigravity 2 | Gemini 2 | 25 + 8 = 33 |
| Grok | Grok | 26 + 9 = 35 |
| Ollama | Ollama | 27 + 10 = 37 |

- 초기 버전에서 Atlas가 Cargo 예제 11개와 공통 라이브러리 노드 1개를 인식했습니다. 자율 작업 예제는 별도로 추가했습니다. 실행 시험에서 `skydive_task_1`을 승인해 165를 확인했습니다. 계정별 시험은 개별 CLI와 로컬 모델을 통해 실행했습니다.
- 전용 Chrome에서 입력, 확인·초기화 버튼, 공개 예제 페이지, 뒤로 가기와 닫기를 시험했습니다. 오래된 화면 번호와 비밀번호 필드 처리를 검사했습니다.
- 텍스트 편집기에 새 로컬 시험 문서를 열었습니다. 기존 문서를 수정하지 않았습니다.
- 영상은 ScreenCaptureKit이 제공하는 연속된 창 버퍼를 시간 순서대로 모델에 전달합니다. 한 실행에서 12프레임씩 분석한 세 구간의 마지막 프레임은 12, 28, 39였습니다. 계산기 숫자 읽기로 `128 → 128+ → 128+3 → 128+37 → 165`를 확인했습니다. 로컬 모델은 일부 색상, 이동 방향, 숫자나 마지막 변화를 잘못 설명하거나 생략했습니다. 앱의 표시값은 별도로 검증합니다.
- 음성 인식 도구는 컴파일 및 비녹음 권한 확인을 통과했습니다. 이 환경에서 실제 마이크 인식은 권한이 필요해 검증하지 않았습니다. 나머지 앱과 모든 외부 모델 조합도 개별 검증하지 않았습니다.

## 재현

일반 테스트는 외부 모델을 호출하지 않습니다.

```sh
.venv/bin/python -m unittest discover -s tests -v
cargo test --locked --workspace --all-targets
cargo fmt --check
cargo clippy --locked --workspace --all-targets -- -D warnings
```

다음은 앱을 실제로 열고 입력하는 선택 시험입니다. 브라우저 검증은 example.com에 접속합니다. 계산기 시험은 현재 값을 지웁니다. 영상 시험은 계산기 창을 로컬에서 읽습니다. 마지막 시험은 로그인한 서비스에 실제 요청을 보내므로 사용량이 차감될 수 있습니다.

```sh
SKYDIVE_BROWSER_LIVE=1 .venv/bin/python -m unittest discover -s tests -p test_browser.py -v
.venv/bin/python tests/desktop_smoke.py
.venv/bin/python tests/video_smoke.py --live-calculator
.venv/bin/python tests/live_team.py --live-calculator
```
