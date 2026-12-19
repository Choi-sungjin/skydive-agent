// 사용자 승인 후 계산기의 접근성 정보를 읽어 실제 앱 상태를 확인합니다.
fn main() -> std::process::ExitCode {
    skydive_agent::run(env!("CARGO_BIN_NAME"))
}
