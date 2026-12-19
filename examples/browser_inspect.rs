// 사용자 승인 후 로컬 브라우저의 현재 상태를 확인합니다.
fn main() -> std::process::ExitCode {
    skydive_agent::run(env!("CARGO_BIN_NAME"))
}
