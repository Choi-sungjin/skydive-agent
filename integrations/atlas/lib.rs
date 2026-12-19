//! Atlas launches a local Skydive command for each example.
//! The Simulation role can request real PC actions for the user to review.

use std::io::{self, Write};
use std::path::Path;
use std::process::{Command, ExitCode, ExitStatus, Stdio};

fn command(node: &'static str) -> Command {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let mut agent = Command::new(root.join("run-agent"));
    agent
        .current_dir(root)
        .args(["atlas", node])
        .stdin(Stdio::null());
    agent
}

/// The example's compile-time name selects the action in the agent allowlist.
pub fn run(node: &'static str) -> ExitCode {
    dispatch(node, None)
}

/// Only pass task text over the launcher's stdin. Atlas reads the receipt on stdout.
pub fn submit_task(node: &'static str, task: &str) -> ExitCode {
    dispatch(node, Some(task))
}

fn launch(node: &'static str, task: Option<&str>) -> io::Result<ExitStatus> {
    let mut agent = command(node);
    let Some(text) = task else {
        return agent.status();
    };
    let mut child = agent.stdin(Stdio::piped()).spawn()?;
    // Drop the pipe before waiting so the launcher can finish reading to EOF.
    let sent = child.stdin.take().unwrap().write_all(text.as_bytes());
    let status = child.wait()?;
    sent?;
    Ok(status)
}

fn dispatch(node: &'static str, task: Option<&str>) -> ExitCode {
    if std::env::args_os().len() != 1 {
        eprintln!("Atlas 예제는 추가 인자를 받지 않습니다.");
        return ExitCode::from(2);
    }
    match launch(node, task) {
        Ok(status) => ExitCode::from(status.code().unwrap_or(1) as u8),
        Err(error) => {
            eprintln!("Skydive run-agent 실행 실패: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn target_is_local_launcher_with_only_the_fixed_node() {
        let agent = command("shared_status");
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        assert_eq!(agent.get_program(), root.join("run-agent"));
        assert_eq!(agent.get_current_dir(), Some(root));
        assert!(agent.get_args().eq(["atlas", "shared_status"]));
    }
}
