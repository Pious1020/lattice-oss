use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::thread;

use crossbeam_channel::{Receiver, Sender};

use crate::persistence::PROJECT_EXTENSION;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum DialogKind {
    OpenProject,
    SaveProject,
    ImportStl,
    AddAttachment,
    SaveArtifact,
    SavePackage,
}

#[derive(Clone, Debug)]
pub struct DialogResult {
    pub request_id: DialogRequestId,
    pub kind: DialogKind,
    pub path: Option<PathBuf>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct DialogRequestId(u64);

impl DialogRequestId {
    #[cfg(test)]
    pub(crate) const fn for_test(value: u64) -> Self {
        Self(value)
    }
}

pub struct DialogBridge {
    sender: Sender<DialogResult>,
    receiver: Receiver<DialogResult>,
    next_request_id: AtomicU64,
}

impl Default for DialogBridge {
    fn default() -> Self {
        let (sender, receiver) = crossbeam_channel::bounded(16);
        Self {
            sender,
            receiver,
            next_request_id: AtomicU64::new(1),
        }
    }
}

impl DialogBridge {
    pub fn open(&self, kind: DialogKind, suggested_name: Option<String>) -> DialogRequestId {
        let request_id = self.reserve_request_id();
        let sender = self.sender.clone();
        thread::spawn(move || {
            let path = match kind {
                DialogKind::OpenProject => rfd::FileDialog::new()
                    .add_filter("Lattice Windows project", &[PROJECT_EXTENSION])
                    .pick_file(),
                DialogKind::SaveProject => {
                    let mut dialog = rfd::FileDialog::new()
                        .add_filter("Lattice Windows project", &[PROJECT_EXTENSION]);
                    if let Some(name) = suggested_name {
                        dialog = dialog.set_file_name(name);
                    }
                    dialog.save_file()
                }
                DialogKind::ImportStl => rfd::FileDialog::new()
                    .add_filter("STL model", &["stl"])
                    .pick_file(),
                DialogKind::AddAttachment => rfd::FileDialog::new()
                    .add_filter(
                        "Supported attachment",
                        &[
                            "stl",
                            "step",
                            "stp",
                            "png",
                            "jpg",
                            "jpeg",
                            "webp",
                            "pdf",
                            "txt",
                            "md",
                            "csv",
                            "json",
                            "latticeproject",
                            PROJECT_EXTENSION,
                        ],
                    )
                    .pick_file(),
                DialogKind::SaveArtifact => {
                    let mut dialog = rfd::FileDialog::new();
                    if let Some(name) = suggested_name {
                        dialog = dialog.set_file_name(name);
                    }
                    dialog.save_file()
                }
                DialogKind::SavePackage => {
                    let mut dialog = rfd::FileDialog::new().add_filter("ZIP package", &["zip"]);
                    if let Some(name) = suggested_name {
                        dialog = dialog.set_file_name(name);
                    }
                    dialog.save_file()
                }
            };
            let _ = sender.try_send(DialogResult {
                request_id,
                kind,
                path,
            });
        });
        request_id
    }

    fn reserve_request_id(&self) -> DialogRequestId {
        DialogRequestId(
            self.next_request_id
                .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |next| {
                    next.checked_add(1)
                })
                .expect("dialog request identity space exhausted"),
        )
    }

    pub fn drain(&self) -> impl Iterator<Item = DialogResult> + '_ {
        self.receiver.try_iter()
    }
}

pub fn reveal(path: &Path) -> std::io::Result<()> {
    #[cfg(windows)]
    {
        let argument = format!("/select,{}", path.display());
        Command::new("explorer.exe")
            .arg(argument)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        return Ok(());
    }
    #[cfg(target_os = "macos")]
    {
        Command::new("open")
            .arg("-R")
            .arg(path)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        return Ok(());
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let parent = path.parent().unwrap_or_else(|| Path::new("."));
        Command::new("xdg-open")
            .arg(parent)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        return Ok(());
    }
    #[allow(unreachable_code)]
    Err(std::io::Error::new(
        std::io::ErrorKind::Unsupported,
        "reveal is unavailable on this platform",
    ))
}

pub fn open_public_https(url: &str) -> std::io::Result<()> {
    if !crate::validation::is_public_https_url(url) {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "citation is not a public HTTPS URL",
        ));
    }
    #[cfg(windows)]
    {
        Command::new("rundll32.exe")
            .arg("url.dll,FileProtocolHandler")
            .arg(url)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        return Ok(());
    }
    #[cfg(target_os = "macos")]
    {
        Command::new("open")
            .arg(url)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        return Ok(());
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        Command::new("xdg-open")
            .arg(url)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        return Ok(());
    }
    #[allow(unreachable_code)]
    Err(std::io::Error::new(
        std::io::ErrorKind::Unsupported,
        "opening citations is unavailable on this platform",
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dialog_bridge_is_inert_until_explicit_open() {
        let bridge = DialogBridge::default();
        assert_eq!(bridge.drain().count(), 0);
    }

    #[test]
    fn dialog_request_ids_are_unique_without_opening_native_dialogs() {
        let bridge = DialogBridge::default();
        assert_ne!(bridge.reserve_request_id(), bridge.reserve_request_id());
    }
}
