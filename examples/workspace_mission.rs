// Reviewing this node in Atlas proposes one mission. It never approves its own request.
// Change the JSON only. Don't include personal data. The selected planner uses your account.
const MISSION: &str = r#"{
  "planner":"gemini-helium-xhigh",
  "goal":"Python 공식 사이트에서 기초 개념 두 가지를 찾아 한국어로 요약하고 한 페이지 안내문을 만든 뒤 Finder에서 PDF를 선택하세요.",
  "sources":["https://www.python.org/"],
  "outputs":["note","pdf","finder"],
  "required":["Python"],
  "motion_test":false
}"#;

fn main() -> std::process::ExitCode {
    skydive_agent::submit_task(env!("CARGO_BIN_NAME"), MISSION)
}
