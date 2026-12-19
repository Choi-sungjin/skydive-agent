// 사용자 승인 후 브라우저에서 로컬 테스트 페이지를 엽니다.
fn main() -> std::process::ExitCode {
    skydive_agent::run(env!("CARGO_BIN_NAME"))
}
