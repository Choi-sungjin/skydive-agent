// 로컬 Skydive에서 지원하는 PC 제어 명령을 확인합니다.
fn main() -> std::process::ExitCode {
    skydive_agent::run(env!("CARGO_BIN_NAME"))
}
