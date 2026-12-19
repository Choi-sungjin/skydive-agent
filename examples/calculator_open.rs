// 사용자 승인 후 이 컴퓨터의 계산기 앱을 엽니다.
fn main() -> std::process::ExitCode {
    skydive_agent::run(env!("CARGO_BIN_NAME"))
}
