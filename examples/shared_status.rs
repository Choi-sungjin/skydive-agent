// 모든 에이전트가 함께 쓰는 Skydive의 상태를 확인합니다.
fn main() -> std::process::ExitCode {
    skydive_agent::run(env!("CARGO_BIN_NAME"))
}
