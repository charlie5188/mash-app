//! A system-wide key that pauses and continues the current battle run.
use crate::operation_log;
use crate::runner::{BattleRunHandle, LogLevel};
use std::sync::Arc;
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

const SHORTCUT: &str = "ctrl+alt+p";
const LABEL: &str = "⌃⌥P";

/// Holds the key only while a run is active, so other apps keep it otherwise.
pub(super) struct PauseHotkey(Option<tauri::AppHandle>);

impl PauseHotkey {
    /// What to press, if the key is available.
    pub(super) fn label(&self) -> Option<&'static str> {
        self.0.as_ref().map(|_| LABEL)
    }

    /// A key taken by another app costs the shortcut, not the run.
    pub(super) fn register(app: &crate::ProfileApp, run: &Arc<BattleRunHandle>) -> Self {
        let (target, run) = (app.clone(), run.clone());
        let registered =
            app.global()
                .global_shortcut()
                .on_shortcut(SHORTCUT, move |_, _, event| {
                    if event.state != ShortcutState::Pressed {
                        return;
                    }
                    if let Ok(true) = run.toggle_pause() {
                        operation_log::emit(
                            &target,
                            LogLevel::Info,
                            "已请求暂停，当前操作完成后生效",
                        );
                    }
                });
        match registered {
            Ok(()) => {
                operation_log::emit(
                    app,
                    LogLevel::Info,
                    format!("运行期间可随时按 {LABEL} 暂停或继续"),
                );
                Self(Some(app.global().clone()))
            }
            Err(error) => {
                operation_log::emit(
                    app,
                    LogLevel::Warn,
                    format!("无法使用快捷键 {LABEL}，请在 Mash 中点击暂停：{error}"),
                );
                Self(None)
            }
        }
    }
}

impl Drop for PauseHotkey {
    fn drop(&mut self) {
        if let Some(app) = &self.0 {
            let _ = app.global_shortcut().unregister(SHORTCUT);
        }
    }
}
