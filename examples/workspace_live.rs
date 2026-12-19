// Change only the goal and explicitly allowed sites. Never put private data in this file.
// The local owner must approve the direct transfer of window video before any model call.
const LIVE: &str = r#"{
  "planner":"gemini-helium-xhigh",
  "goal":"Python 공식 사이트를 살펴보고 처음 배우는 사람에게 도움이 될 내용을 한국어로 알려 줘.",
  "sites":["https://www.python.org/"],
  "browser":true,
  "documents":false,
  "limit":12
}"#;

fn main() -> std::process::ExitCode {
    skydive_agent::submit_task(env!("CARGO_BIN_NAME"), LIVE)
}
