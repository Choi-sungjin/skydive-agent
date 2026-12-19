// 공유 요청의 처리 결과를 확인합니다.
fn main() -> std::process::ExitCode {
    skydive_agent::run(env!("CARGO_BIN_NAME"))
}
