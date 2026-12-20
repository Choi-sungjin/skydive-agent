# 에이전트, 모델, 계정 선택 검증

이 Mac에서 상단 바 선택기를 실제로 열고 로컬 명령과 모델 연결 23개를 각각 선택했습니다. 변경을 취소할 때 기존 조합과 작성 중인 한글 초안이 유지되는지 확인했습니다. 같은 Gemini 모델에서 계정만 변경했을 때 이전 세션의 자동 제어 권한과 대화가 해제됐습니다.

다음 표는 선택기에 표시하는 이름과 실제 요청에 사용하는 ID를 연결합니다. Gemini 계정 1과 계정 2는 각각 기존 Atlas의 첫 번째, 두 번째 프로필입니다. Claude의 개인과 팀은 각각의 로그인 설정을 사용합니다. 로그인 계정에 따라 선택 가능한 모델은 달라질 수 있습니다. 기본 모델은 시험 당시의 응답입니다.

| 에이전트 | 모델 | 계정 | planner | 호출 확인 |
|---|---|---|---|---|
| 로컬 | 기기 명령 | 이 Mac | `local` | 기기 명령 |
| Gemini | Helium XHigh | 계정 1 | `gemini-helium-xhigh` | `gemini-helium-xhigh` |
| Gemini | Helium XHigh | 계정 2 | `gemini-helium-xhigh-2` | `gemini-helium-xhigh` |
| Gemini | Neon High | 계정 1 | `gemini-first` | `gemini-4-neon-high` |
| Gemini | Neon High | 계정 2 | `gemini-second` | `gemini-4-neon-high` |
| Claude | 기본 모델 | 개인 | `claude-personal` | `claude-opus-5-5` |
| Claude | 기본 모델 | 팀 | `claude-team` | `claude-sonnet-5-5` |
| Claude | Opus 5.5 | 개인 | `claude-personal-opus-5-5` | `claude-opus-5-5` |
| Claude | Opus 5.5 | 팀 | `claude-team-opus-5-5` | `claude-opus-5-5` |
| Claude | Sonnet 5.5 | 개인 | `claude-personal-sonnet-5-5` | `claude-sonnet-5-5` |
| Claude | Sonnet 5.5 | 팀 | `claude-team-sonnet-5-5` | `claude-sonnet-5-5` |
| Codex | 기본 모델 | 현재 계정 | `codex` | `gpt-6.3-astra` |
| Codex | GPT-6.3 Astra | 현재 계정 | `codex-gpt-6.3-astra` | `gpt-6.3-astra` |
| Codex | GPT-6.2 Sol | 현재 계정 | `codex-gpt-6.2-sol` | `gpt-6.2-sol` |
| Codex | GPT-6.2 Astra | 현재 계정 | `codex-gpt-6.2-astra` | `gpt-6.2-astra` |
| Codex | GPT-6.1 Terra | 현재 계정 | `codex-gpt-6.1-terra` | `gpt-6.1-terra` |
| Codex | GPT-6.1 Sol | 현재 계정 | `codex-gpt-6.1-sol` | `gpt-6.1-sol` |
| Codex | GPT-6 Astra | 현재 계정 | `codex-gpt-6-astra` | `gpt-6-astra` |
| Codex | GPT-6 Sol | 현재 계정 | `codex-gpt-6-sol` | `gpt-6-sol` |
| Codex | GPT-6 Luna | 현재 계정 | `codex-gpt-6-luna` | `gpt-6-luna` |
| Codex | GPT-5.6 Luna | 현재 계정 | `codex-gpt-5.6-luna` | `gpt-5.6-luna` |
| Grok | Grok 4.6 | 현재 계정 | `grok` | `grok-4.6` |
| Muse | Glimmer 1.5 · 30B | 이 Mac | `muse-glimmer-1.5` | `muse-glimmer-1.5:30b` |
| Qwen | Qwen3-VL · 2B | 이 Mac | `ollama-vl` | `qwen3-vl:2b-instruct` |

## 검증 범위

- 모델마다 기존 연결을 통해 공개 단어 하나를 요청했습니다. 응답 내용과 실제 모델 식별자를 확인했습니다. Gemini는 ACP 세션의 모델과 추론 수준을 확인합니다. 각 계정의 이메일과 인증 정보는 수집하지 않았습니다.
- 별도 실행한 상단 바에서 Gemini 두 계정과 두 모델, Claude 개인 Sonnet과 팀 Opus, Codex GPT-6.2 Sol에 실제로 요청했습니다. 처음 한국어로 요청했을 때 한 응답이 영어 단어를 한국어로 번역해 영문을 그대로 반환하라는 문장으로 다시 확인했습니다.
- 실제 공개 웹페이지를 전용 Chrome에서 열었습니다. 로컬 명령을 포함한 24개 선택지 모두에서 웹 이름표가 화면에 보이고 macOS 스크롤 커서의 이름도 일치했으며 페이지 위치가 이동했습니다. 커서 시험은 모델 호출과 분리해 각 선택지의 ID를 실제 조작기에 전달했습니다.
- Foxglove에서 실제 클릭에 표시된 Gemini와 Claude 이름을 확인했습니다. 처음 사용한 짧은 기록에서는 재생 시간 증가를 확인하지 못했습니다. Gazebo Sim에서 10.2초 동안 수집한 기록으로 다시 시험해 재생이 진행되는 것까지 확인한 뒤 두 앱을 닫았습니다.
- 선택기 및 연결 시험은 짧은 텍스트 요청을 사용합니다. [다중 앱 영상 및 음성 시험](conversation-runs.md)은 이전의 별도 측정이며 이번에 추가한 모든 모델 조합의 자율 작업 성능을 의미하지 않습니다.

## 재현

처음 두 검사는 macOS 손쉬운 사용 권한이 필요합니다. 세 번째 명령은 지정한 로그인 계정의 사용량을 소비할 수 있습니다.

```sh
.venv/bin/python -B tests/live_profile_picker.py
.venv/bin/python -B tests/live_pointer_profiles.py
.venv/bin/python -B tests/live_profile_routes.py --live gemini-first gemini-second
```

`./run-agent capabilities`의 `profiles` 배열에서 조합을 찾고, 해당 `id`를 기존 명령의 `--planner`에 지정하세요. `local`은 상단 바의 기기 명령용이며 자율 작업의 planner 목록에서는 제외됩니다.
