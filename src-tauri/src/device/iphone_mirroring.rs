//! The phone shown by macOS iPhone Mirroring. The sidecar owns the capture helper
//! and converts the wide picture to 16:9, so runners see an ordinary 1080p device.
use crate::platform;
use crate::screen::SidecarClient;
use base64::Engine;
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::PathBuf;
use tauri::Manager;

/// Optional per-account calibration that replaces the bundled layouts.
const LAYOUT_FILE: &str = "iphone_mirroring_layouts.json";

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Binding {
    helper: PathBuf,
    layouts: Option<PathBuf>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Status {
    running: bool,
    screen_recording: bool,
    accessibility: bool,
    window: Option<Window>,
}

#[derive(Debug, Deserialize)]
struct Window {
    width: f64,
    height: f64,
}

impl Status {
    /// Whether a task can start, and what the user should do or see.
    pub(super) fn describe(&self) -> (bool, &'static str) {
        if !self.running {
            return (false, "请先打开「iPhone 镜像」并连接手机");
        }
        let Some(window) = &self.window else {
            return (false, "找不到 iPhone 镜像窗口，请取消最小化并放在当前桌面");
        };
        // Starting a session asks for a missing permission, so selection stays possible.
        if !self.screen_recording {
            return (
                false,
                "缺少「屏幕录制」权限，点击「检查画面」后按系统提示允许",
            );
        }
        if !self.accessibility {
            return (
                false,
                "缺少模拟鼠标点击的权限，请在系统设置 → 隐私与安全性 → System & App Protection Override 中允许 Mash 控制整台 Mac（macOS 27.3 之前为「辅助功能」）",
            );
        }
        if window.width <= window.height {
            return (true, "iPhone 镜像 · 当前竖屏，请打开 FGO");
        }
        (true, "iPhone 镜像")
    }
}

impl Binding {
    pub(super) fn open(app: &crate::ProfileApp) -> Result<Self, String> {
        let layouts = app.data_root().join(LAYOUT_FILE);
        Ok(Self {
            helper: platform::iphone_mirroring_helper(app.global().path().resource_dir().ok())?,
            layouts: layouts.is_file().then_some(layouts),
        })
    }

    pub(super) fn status(&self) -> Result<Status, String> {
        serde_json::from_value(platform::iphone_mirroring_status(&self.helper)?)
            .map_err(|_| "iPhone 镜像助手返回了无效状态".into())
    }

    pub(crate) fn params(&self) -> Value {
        json!({"helperPath": self.helper, "layoutPath": self.layouts})
    }

    fn png(&self, app: &crate::ProfileApp) -> Result<Vec<u8>, String> {
        let data = recognition_client(app)?.mirror_snapshot(self)?;
        base64::engine::general_purpose::STANDARD
            .decode(data)
            .map_err(|error| error.to_string())
    }
}

/// Unlike other sources, a snapshot needs templates: they decide how the wide
/// picture is arranged.
pub(super) fn recognition_client(app: &crate::ProfileApp) -> Result<SidecarClient, String> {
    let server = *app
        .state::<std::sync::Mutex<crate::Server>>()
        .lock()
        .unwrap();
    crate::commands::automation::spawn_configured_sidecar(app, server)
}

impl super::ConnectedDevice for Binding {
    fn frame_source(&self, _: &crate::ProfileApp) -> Result<super::FrameSource<'_>, String> {
        Ok(super::FrameSource::IphoneMirroring(self))
    }
    fn reserve(
        &self,
        operation: &crate::device_operation::OperationCancellation,
    ) -> Result<(), String> {
        // A Mac mirrors one phone at a time.
        operation.bind_native("iphone-mirroring", None)
    }
    fn screenshot_png(&self, app: &crate::ProfileApp) -> Result<Vec<u8>, String> {
        self.png(app)
    }
    fn tap_session(&self, app: &crate::ProfileApp) -> Result<super::TapSession, String> {
        let mut client = recognition_client(app)?;
        let size = client
            .start_mirror(self)
            .map_err(|error| error.to_string())?;
        let (size, touch) = self.input(app, "lottery", &client, size)?;
        Ok(super::TapSession {
            size,
            touch,
            _stream: Some(client),
        })
    }
    fn matches_stream(&self, client: &SidecarClient) -> bool {
        client.active_mirror() == Some(self)
    }
    fn input(
        &self,
        _: &crate::ProfileApp,
        _: &str,
        client: &SidecarClient,
        size: (u32, u32),
    ) -> Result<super::Input, String> {
        let control = client
            .mirror_control(self)
            .ok_or("iPhone 镜像点击通道不可用，请重新连接")?;
        Ok((size, crate::touch::build_native(control, size)))
    }
    fn screenshot_to_file(&self, app: &crate::ProfileApp) -> Result<PathBuf, String> {
        let path = std::env::temp_dir().join(format!("mash-{}.png", uuid::Uuid::new_v4()));
        std::fs::write(&path, self.png(app)?).map_err(|error| error.to_string())?;
        Ok(path)
    }
    fn diagnostic_device_info(&self) -> Value {
        json!({"backend": "iphoneMirroring", "customLayouts": self.layouts.is_some()})
    }
    fn diagnostic_display_info(&self) -> Value {
        json!({"backend": "iphoneMirroring"})
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn binding() -> Binding {
        Binding {
            helper: "/helper".into(),
            layouts: None,
        }
    }

    fn started(source: &str) -> Value {
        json!({"ok": true, "width": 1920, "height": 1080, "displayId": 0,
            "control": {"version": 1, "streamId": "phone-1", "source": source}})
    }

    #[test]
    fn stream_binds_control_to_this_window_only() {
        let mut client = SidecarClient::scripted([started("iphoneMirroring")]);
        assert_eq!(client.start_mirror(&binding()).unwrap(), (1920, 1080));
        let request = &client.scripted_requests()[0];
        assert_eq!(request["cmd"], "start_mirror_stream");
        assert_eq!(request["helperPath"], "/helper");
        assert_eq!(request["control"], true);
        assert!(request["layoutPath"].is_null());
        assert_eq!(
            client.mirror_control(&binding()).unwrap().source,
            "iphoneMirroring"
        );
        let recalibrated = Binding {
            layouts: Some("/custom.json".into()),
            ..binding()
        };
        assert!(client.mirror_control(&recalibrated).is_none());
        assert!(client.active_native_game().is_none());
        assert!(!client.can_reuse_stream(Some("emulator-5554"), 0));
    }

    #[test]
    fn stream_without_matching_control_is_rejected() {
        for reply in [
            started("mumu"),
            json!({"ok": true, "width": 1920, "height": 1080}),
        ] {
            let mut client = SidecarClient::scripted([reply, json!({"ok": true})]);
            assert!(client.start_mirror(&binding()).is_err());
            assert_eq!(client.scripted_requests()[1]["cmd"], "stop_stream");
            assert_eq!(client.stream_size(), None);
        }
    }

    #[test]
    fn failed_start_keeps_the_helper_reason() {
        let mut client = SidecarClient::scripted([json!({"ok": false, "error": "当前是竖屏"})]);
        let error = client.start_mirror(&binding()).unwrap_err().to_string();
        assert!(error.contains("当前是竖屏"), "{error}");
    }

    #[test]
    fn status_reports_the_first_thing_to_fix() {
        let status = |running, window: Value, screen, accessibility| {
            let value = json!({"running": running, "window": window,
                "screenRecording": screen, "accessibility": accessibility});
            serde_json::from_value::<Status>(value).unwrap()
        };
        let landscape = json!({"width": 850.0, "height": 390.0});
        assert!(!status(false, Value::Null, true, true).describe().0);
        assert!(status(true, Value::Null, true, true)
            .describe()
            .1
            .contains("窗口"));
        assert!(status(true, landscape.clone(), false, false)
            .describe()
            .1
            .contains("屏幕录制"));
        assert!(status(true, landscape.clone(), true, false)
            .describe()
            .1
            .contains("辅助功能"));
        assert_eq!(
            status(true, landscape, true, true).describe(),
            (true, "iPhone 镜像")
        );
        let portrait = json!({"width": 390.0, "height": 850.0});
        assert!(status(true, portrait, true, true)
            .describe()
            .1
            .contains("竖屏"));
    }
}
