//! Locates and queries the macOS helper that drives the iPhone Mirroring window.
use super::{external_command, output_with_timeout};
use std::path::{Path, PathBuf};
use std::time::Duration;

const HELPER: &str = "resources/iphone-mirroring/mash-mirror-helper";

pub(crate) fn supports_iphone_mirroring() -> bool {
    cfg!(target_os = "macos")
}

pub(crate) fn iphone_mirroring_helper(resource_dir: Option<PathBuf>) -> Result<PathBuf, String> {
    let bundled = resource_dir.map(|base| base.join(HELPER));
    #[cfg(debug_assertions)]
    let bundled = Some(PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(HELPER))
        .filter(|path| path.is_file())
        .or(bundled);
    bundled
        .filter(|path| path.is_file())
        .ok_or("缺少 iPhone 镜像助手程序，请重新安装 Mash".into())
}

/// Read-only: `status` never opens a permission prompt, so it is safe to poll.
pub(crate) fn iphone_mirroring_status(helper: &Path) -> Result<serde_json::Value, String> {
    let output = output_with_timeout(
        external_command(helper).arg("status"),
        Duration::from_secs(5),
    )
    .map_err(|error| format!("无法运行 iPhone 镜像助手: {error}"))?;
    serde_json::from_slice(&output.stdout).map_err(|_| "iPhone 镜像助手返回了无效状态".into())
}
