mod build_support;

fn main() {
    let root = std::path::PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").unwrap());
    println!("cargo:rerun-if-changed=../sidecar/cv-code/mash_cv");
    build_support::stage_cv_code(
        &root.join("../sidecar/cv-code/mash_cv"),
        &root.join("resources/mash-cv-code/mash_cv"),
    )
    .expect("stage bundled mash-cv code");
    write_template_inventory();
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        build_mirror_helper(&root);
    }
    tauri_build::build()
}

/// Bundled next to the other macOS resources and started by the sidecar.
fn build_mirror_helper(root: &std::path::Path) {
    let sources =
        ["main.swift", "panel.swift"].map(|name| root.join("macos/mirror-helper").join(name));
    for source in &sources {
        println!("cargo:rerun-if-changed={}", source.display());
    }
    let directory = root.join("resources/iphone-mirroring");
    std::fs::create_dir_all(&directory).expect("create mirror helper directory");
    let output = directory.join("mash-mirror-helper");
    println!("cargo:rerun-if-changed={}", output.display());
    let arch = match std::env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
        Ok("aarch64") => "arm64",
        _ => "x86_64",
    };
    let status = std::process::Command::new("xcrun")
        .args(["swiftc", "-O", "-swift-version", "5", "-target"])
        .arg(format!("{arch}-apple-macosx15.0"))
        .args(&sources)
        .arg("-o")
        .arg(&output)
        .status()
        .expect("run swiftc, install the Xcode Command Line Tools first");
    assert!(
        status.success(),
        "failed to compile the iPhone Mirroring helper"
    );
}

fn write_template_inventory() {
    use std::{env, fs, path::Path};

    fn collect(root: &Path, directory: &Path, prefix: &str, keys: &mut Vec<String>) {
        for entry in fs::read_dir(directory).expect("read bundled template directory") {
            let path = entry.expect("read bundled template entry").path();
            if path.is_dir() {
                collect(root, &path, prefix, keys);
            } else if path
                .extension()
                .is_some_and(|ext| ext.eq_ignore_ascii_case("png"))
            {
                let key = path
                    .strip_prefix(root)
                    .unwrap()
                    .with_extension("")
                    .to_string_lossy()
                    .replace('\\', "/");
                keys.push(format!("{prefix}/{key}"));
            }
        }
    }

    let manifest = env::var("CARGO_MANIFEST_DIR").unwrap();
    let root = Path::new(&manifest).join("resources/servers");
    println!("cargo:rerun-if-changed=resources/servers");
    let mut keys = Vec::new();
    for server in ["shared", "jp", "cn", "tw"] {
        let templates = root.join(server).join("templates");
        collect(&templates, &templates, server, &mut keys);
    }
    keys.sort();
    let output = env::var("OUT_DIR").unwrap();
    fs::write(
        Path::new(&output).join("template-keys.txt"),
        keys.join("\n"),
    )
    .expect("write bundled template inventory");
}
