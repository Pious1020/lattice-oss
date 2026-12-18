use std::{
    env, fs, io,
    os::unix::fs::PermissionsExt,
    path::PathBuf,
    process::Command,
    time::{SystemTime, UNIX_EPOCH},
};

#[test]
fn exported_bridge_owned_backend_teardown_smoke() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let repository_root = root
        .ancestors()
        .find(|candidate| {
            candidate.join("pyproject.toml").is_file()
                && candidate.join("apps/api/api/main.py").is_file()
        })
        .expect("repository root should contain the backend")
        .to_path_buf();

    let unique = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("clock should be after unix epoch")
        .as_nanos();
    let temp_dir = env::temp_dir().join(format!("lattice-backend-owned-smoke-{unique}"));
    fs::create_dir(&temp_dir).expect("create smoke PATH directory");
    let result = (|| -> io::Result<()> {
        let fake_backend = env!("CARGO_BIN_EXE_lattice-swift-bridge-fake-backend");
        let uv = temp_dir.join("uv");
        fs::copy(fake_backend, &uv)?;
        let mut permissions = fs::metadata(&uv)?.permissions();
        permissions.set_mode(0o755);
        fs::set_permissions(&uv, permissions)?;

        let output = Command::new(env!(
            "CARGO_BIN_EXE_lattice-swift-bridge-backend-owned-smoke"
        ))
        .current_dir(repository_root)
        .env("PATH", &temp_dir)
        .env_remove("ZAI_API_KEY")
        .output()?;
        if !output.status.success() {
            return Err(io::Error::other(format!(
                "backend-owned smoke failed ({}):\n{}\n{}",
                output.status,
                String::from_utf8_lossy(&output.stdout),
                String::from_utf8_lossy(&output.stderr)
            )));
        }
        let stdout = String::from_utf8_lossy(&output.stdout);
        for marker in [
            "preflight: port 8000 is free",
            "created inert runtime",
            "sent launch",
            "backend_status ownership=owned started_by_app=true",
            "runs_loaded runs=0",
            "shutdown complete",
            "destroyed runtime",
            "port 8000 is bindable again",
        ] {
            assert!(
                stdout.contains(marker),
                "missing smoke marker {marker:?}: {stdout}"
            );
        }
        Ok(())
    })();
    let _ = fs::remove_dir_all(&temp_dir);
    result.expect("owned backend smoke helper should succeed");
}
