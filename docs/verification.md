# 동작 검증

Apple Silicon Mac에서 로컬 작업 창과 실제 앱을 사용했습니다. 결과는 이 시험 환경에서 확인한 범위입니다.

## 에이전트별 실행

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

- Atlas가 Cargo 예제 11개와 공통 라이브러리 노드 1개를 인식했습니다. 실행 시험에서 `skydive_task_1`을 승인해 165를 확인했습니다. 계정별 시험은 개별 CLI와 로컬 모델을 통해 실행했습니다.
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
