// 개발 역할에서는 TASK 문자열만 수정하세요. 소스에 비밀이나 개인정보를 넣지 마세요.
// 변경안을 검토하고 적용한 뒤 시뮬레이션 역할로 실행하면 사용자 승인 대기열에 등록됩니다.
const TASK: &str = "브라우저에서 https://example.com 열기";

fn main() -> std::process::ExitCode {
    skydive_agent::submit_task(env!("CARGO_BIN_NAME"), TASK)
}
