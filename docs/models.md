# 모델별 실기 결과

2026년 12월 20일 한국 시간 기준, 이 Mac에 로그인한 9개 경로를 하나씩 실제로 호출했습니다. 아래 모델 ID는 해당 실행에서 확인한 값입니다. 다른 기기나 계정의 기본 모델은 다를 수 있습니다. [실행별 시간과 단계](live-agents.json)

## 컨텍스트로 문구 옮기기

전용 Chrome을 실행할 때마다 새 한국어 문구와 위치를 정해 **컨텍스트**에만 넣었습니다. 프롬프트에는 수행할 일만 적었습니다. 각 모델은 직접 다음 동작을 고르고 결과를 확인하며 입력, 확인, 문구 위치 변경, 새로고침을 진행했습니다. 검증기는 페이지를 다시 읽은 뒤 렌더링된 문구와 배치 좌표가 처음 요청과 일치하는지 독립적으로 검사했습니다. 모델이 완료했다고 답해도 불일치하면 실패로 기록했습니다.

| 연결 | 응답에서 확인한 모델 | 라이브 화면 입력 | 검증을 통과한 실행 |
|---|---|---|---|
| Codex | gpt-6.3-astra | 버튼·입력란 정보 | 오른쪽 · 49.5초 |
| Claude 개인 | claude-opus-5-5 | 버튼·입력란 정보 | 오른쪽 · 25.1초 |
| Claude 팀 | claude-sonnet-5-5 | 버튼·입력란 정보 | 가운데 · 22.6초 |
| Gemini Neon 1 | gemini-4-neon-high | 직접 MP4 | 오른쪽 · 131.4초 |
| Gemini Neon 2 | gemini-4-neon-high | 직접 MP4 | 오른쪽 · 125.2초 |
| Gemini Helium 1 | gemini-helium-xhigh | 직접 MP4 | 오른쪽 · 134.0초 |
| Gemini Helium 2 | gemini-helium-xhigh | 직접 MP4 | 오른쪽 · 106.2초 |
| Grok | grok-4.6 | 버튼·입력란 정보 | 가운데 · 81.9초 |
| Ollama | qwen2.5:1.5b | 버튼·입력란 정보 | 보완 후 가운데 · 13.4초, 오른쪽 · 10.8초 |

**제한 사항**

- Gemini 네 경로에는 현재 창의 실제 MP4와 조작 가능한 위치·종류를 보냅니다. 별도로 생성한 숫자 세 묶음이 바뀌는 영상에서 네 경로 모두 순서를 맞혔습니다. 화면 전송은 승인 후에만 시작합니다.
- Codex·Claude·Grok·Ollama로 연결한 현재 라이브 어댑터는 MP4를 직접 전달하지 않습니다. 대신 선택한 창의 버튼 이름, 입력란, 위치, 페이지 제목과 상태를 전달합니다. 이 제한은 이 프로그램에서 시험한 연결 방식에 해당합니다. 영상 전송이 실패하면 자동으로 다른 모델에 넘기지 않습니다.
- Qwen은 처음에는 같은 버튼과 이동 명령을 반복해 단계 제한에 걸렸습니다. 이후 왼쪽·가운데·오른쪽을 고르는 과정에서 가운데 요청을 오른쪽으로 처리하는 오류도 있었습니다. 중복 동작을 제한하고 특정 방향을 암시하던 예시를 수정한 뒤 가운데와 오른쪽을 각각 재시험했습니다. 성공 기록이 모든 요청에서의 정확도를 보장하지 않습니다.
- 표시한 시간은 완료까지 걸린 개별 실측입니다. 화면 전달 방식과 계정 상태가 서로 달라 속도 순위로 해석하기 어렵습니다.

## 음성·텍스트

프롬프트와 컨텍스트는 같은 한국어 입력 처리를 사용하며 개별 편집할 수 있습니다. 커서 위치, 드래그 이동, 선택한 줄 바꾸기, 받아쓰기 중 선택 보존, 결과 창과 메인 창 이동, 축소와 새로고침을 검증했습니다. Mac의 Yuna 합성 음성으로 “계산기를 열어 주세요”를 만든 뒤 기기 내 Whisper가 “계산기를 열어주세요”로 인식했습니다. 실제 사용자 음성 녹음과 스피커 청취는 이 시험에 포함하지 않았습니다.

## 재현

다음 두 명령은 외부 모델을 호출하지 않습니다. 두 번째 명령에는 선택 사항인 Whisper와 Mac 한국어 음성이 필요합니다.

```sh
.venv/bin/python tests/front_smoke.py
.venv/bin/python tests/voice_roundtrip.py
```

아래 명령은 **실제로 계정의 모델을 호출**하고 사용량을 소모합니다. 모델에 보내는 것은 합성 영상, 테스트 목표와 임시 브라우저의 연습 화면 또는 컨트롤 정보입니다. 필요한 계정만 선택할 수 있습니다.

```sh
.venv/bin/python tests/live_video_profiles.py --live
.venv/bin/python tests/live_profiles.py --live codex claude-personal claude-team grok ollama gemini-first gemini-second gemini-helium-xhigh gemini-helium-xhigh-2
.venv/bin/python tests/live_profiles.py --live ollama --position center
.venv/bin/python tests/live_profiles.py --live ollama --position right
```
