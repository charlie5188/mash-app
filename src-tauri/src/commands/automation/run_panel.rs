//! Pause and stop buttons that stay beside the mirrored phone during a run.
//! The panel also reports when the phone is picked up and the mirroring ends.
use crate::operation_log;
use crate::runner::{BattleRunHandle, LogLevel, RunnerState};
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

pub(super) struct RunPanel {
    child: Child,
    closed: Arc<AtomicBool>,
}

impl RunPanel {
    /// The panel is a convenience. The run continues without it.
    pub(super) fn open(
        app: &crate::ProfileApp,
        run: &Arc<BattleRunHandle>,
        shortcut: Option<&str>,
    ) -> Option<Self> {
        match Self::spawn(app, run, shortcut) {
            Ok(panel) => Some(panel),
            Err(error) => {
                operation_log::emit(
                    app,
                    LogLevel::Warn,
                    format!("无法显示刷本控制条，请在 Mash 中操作：{error}"),
                );
                None
            }
        }
    }

    fn spawn(
        app: &crate::ProfileApp,
        run: &Arc<BattleRunHandle>,
        shortcut: Option<&str>,
    ) -> Result<Self, String> {
        use tauri::Manager;
        let helper =
            crate::platform::iphone_mirroring_helper(app.global().path().resource_dir().ok())?;
        let mut command = crate::platform::external_command(helper);
        command.arg("panel");
        if let Some(label) = shortcut {
            command.args(["--shortcut", label]);
        }
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|error| error.to_string())?;
        let mut input = child.stdin.take().expect("piped stdin");
        let output = child.stdout.take().expect("piped stdout");

        run.phone_watched.store(true, Ordering::Relaxed);
        let (target, clicked) = (app.clone(), run.clone());
        std::thread::spawn(move || {
            for line in BufReader::new(output).lines().map_while(Result::ok) {
                if let Some(message) = handle_event(&clicked, &line) {
                    operation_log::emit(&target, LogLevel::Info, message);
                }
            }
            // Without the panel nobody can report that the phone is back.
            clicked.phone_watched.store(false, Ordering::Relaxed);
            clicked.set_phone_away(false);
        });

        let closed = Arc::new(AtomicBool::new(false));
        let (done, run) = (closed.clone(), run.clone());
        std::thread::spawn(move || {
            let mut shown = None;
            while !done.load(Ordering::Relaxed) {
                let status = (status(&run), run.progress_snapshot().completed_runs);
                if shown != Some(status) {
                    let line = serde_json::json!({"state": status.0, "completed": status.1});
                    if writeln!(input, "{line}").is_err() {
                        return;
                    }
                    shown = Some(status);
                }
                std::thread::sleep(Duration::from_millis(100));
            }
        });
        Ok(Self { child, closed })
    }
}

impl Drop for RunPanel {
    fn drop(&mut self) {
        self.closed.store(true, Ordering::Relaxed);
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn handle_event(run: &BattleRunHandle, action: &str) -> Option<&'static str> {
    match action {
        "pause" => run
            .toggle_pause()
            .is_ok_and(|paused| paused)
            .then_some("已请求暂停，当前操作完成后生效"),
        "stop" => {
            run.request_stop();
            Some("已请求停止自动化")
        }
        "away" => {
            run.set_phone_away(true);
            None
        }
        "back" => {
            run.set_phone_away(false);
            Some("iPhone 镜像已重新连接，点击继续后接着运行")
        }
        _ => None,
    }
}

fn status(run: &BattleRunHandle) -> &'static str {
    let state = run.state.lock().unwrap();
    let pause = run.pause.load(Ordering::Relaxed);
    if run.cancel.load(Ordering::Relaxed) {
        "stopping"
    } else if *state == RunnerState::Paused {
        // Without a request the run waits for a decision about the formation.
        if pause {
            "paused"
        } else {
            "checking"
        }
    } else if pause {
        "pausing"
    } else {
        "running"
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::runner::RunnerLifecycleEvent;

    #[test]
    fn clicks_drive_the_run_and_the_panel_follows_it() {
        let run = BattleRunHandle::new(uuid::Uuid::new_v4(), RunnerState::Running, None);
        assert_eq!(status(&run), "running");
        assert!(handle_event(&run, "pause").is_some());
        assert_eq!(status(&run), "pausing");
        run.transition_lifecycle(RunnerLifecycleEvent::PauseEntered);
        assert_eq!(status(&run), "paused");
        assert!(handle_event(&run, "pause").is_none());
        run.transition_lifecycle(RunnerLifecycleEvent::PauseEnded);
        assert_eq!(status(&run), "running");

        run.transition_lifecycle(RunnerLifecycleEvent::VerificationBlocked);
        assert_eq!(status(&run), "checking");
        assert!(handle_event(&run, "pause").is_none());
        assert_eq!(status(&run), "checking");

        run.transition_lifecycle(RunnerLifecycleEvent::VerificationResolved);
        assert!(handle_event(&run, "away").is_none());
        assert_eq!(status(&run), "pausing");
        assert!(handle_event(&run, "pause").is_none());
        assert_eq!(status(&run), "pausing");
        assert!(handle_event(&run, "back").is_some());
        assert_eq!(status(&run), "pausing");

        assert!(handle_event(&run, "unknown").is_none());
        assert!(!run.cancel.load(Ordering::Relaxed));
        assert!(handle_event(&run, "stop").is_some());
        assert_eq!(status(&run), "stopping");
    }
}
