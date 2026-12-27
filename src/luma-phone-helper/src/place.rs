// SPDX-License-Identifier: Apache-2.0
//! Puts the firmware into the installed Luma, whose root file system is
//! mounted for this and for nothing else.

use crate::android::Android;
use crate::guard::Target;
use crate::phone::Phone;
use crate::{Outcome, gpt, log, sha256, storage, sys};
use std::fs::{self, File};
use std::io::{self, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

const MOUNT: &str = "/run/luma-phone/root";
/// Inside the installed Luma's `/var`.
pub const RECEIPT: &str = "lib/luma-phone/receipt.json";
pub const BOOT: &str = "lib/luma-phone/boot.img";
/// Written by the slot step (`boot.rs`) and by the program that reports it. The
/// last one is the start unit's condition.
const SLOT_STEP: [&str; 3] = ["lib/luma-phone/boot-slots.json", "lib/luma-phone/slot-tries", "lib/luma-phone/reported"];
const LABEL: &str = "system_u:object_r:var_lib_t:s0";

struct Mounted {
    path: PathBuf,
    // After the unmount in drop(); fields drop later than drop() runs.
    _window: sys::Window,
}

impl Mounted {
    fn new(target: &Target, image: u64, read_only: bool) -> io::Result<Mounted> {
        let part = gpt::find(target, image, "LumaRoot")?;
        let window = target.window(part.offset, part.length, read_only)?;
        let path = PathBuf::from(MOUNT);
        fs::create_dir_all(&path)?;
        let mut flags = libc::MS_NODEV | libc::MS_NOSUID | libc::MS_NOEXEC;
        let mut options = "";
        if read_only {
            flags |= libc::MS_RDONLY;
            options = "noload";
        }
        sys::mount(window.path(), &path, "ext4", flags, options)?;
        Ok(Mounted { path, _window: window })
    }
}

impl Drop for Mounted {
    fn drop(&mut self) {
        if let Err(e) = sys::unmount(&self.path) {
            log::line(&format!("place: unmount: {e}"));
        }
    }
}

/// Create the folders of `path` below `base` that don't exist, with a label.
fn folders(base: &Path, path: &Path) -> io::Result<()> {
    let mut at = base.to_path_buf();
    for part in path.components() {
        at.push(part);
        match fs::DirBuilder::new().mode(0o755).create(&at) {
            Ok(()) => sys::set_label(&at, LABEL)?,
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

fn write_file(base: &Path, to: &str, data: &[u8]) -> io::Result<()> {
    let to = Path::new(to);
    if let Some(parent) = to.parent() {
        folders(base, parent)?;
    }
    let path = base.join(to);
    let new = path.with_file_name(format!(".{}.new", path.file_name().unwrap_or_default().to_string_lossy()));
    let _ = fs::remove_file(&new);
    let mut file = fs::OpenOptions::new().write(true).create_new(true).mode(0o644).open(&new)?;
    file.write_all(data)?;
    file.sync_all()?;
    sys::set_label(&new, LABEL)?;
    fs::rename(new, path)
}

/// The installed Luma does its slot step again at the next start: the computer
/// starts it from memory and waits for its report. The step looks at the slots
/// first, and writes nothing where all is well.
pub fn slot_step_again(target: &Target, phone: &Phone) -> Outcome<()> {
    use crate::guard::Disk;
    let failed = |e| storage("last step", e);
    // The whole partition: the installed Luma has grown.
    let root = Mounted::new(target, target.size(), false).map_err(failed)?;
    for name in SLOT_STEP {
        match fs::remove_file(root.path.join(&phone.var).join(name)) {
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(failed(e)),
            _ => {}
        }
    }
    sys::sync_filesystem(&File::open(&root.path).map_err(failed)?).map_err(failed)
}

/// `boot` is Luma's own boot image, for the slot step of the installed Luma.
pub fn firmware(target: &Target, image: u64, digest: &str, phone: &Phone, android: &Android, boot: Option<&[u8]>) -> Outcome<()> {
    let failed = |e| storage("firmware", e);
    let store = format!("{}/{}", phone.var, phone.firmware);
    let boot_digest = boot.map(sha256);
    let receipt = serde_json::json!({
        "boot": boot_digest,
        "image": digest,
        "android": android.version.fingerprint,
        "android_slot": android.slot.suffix(),
        "firmware": android.firmware.iter().map(|f| (f.to.clone(), f.sha256.clone())).collect::<std::collections::BTreeMap<_, _>>(),
    });
    {
        let root = Mounted::new(target, image, false).map_err(failed)?;
        if !root.path.join(&phone.var).is_dir() {
            return Err(storage("firmware", format!("no {} in the image", phone.var)));
        }
        let old = root.path.join(&store);
        if old.exists() {
            fs::remove_dir_all(&old).map_err(failed)?;
        }
        for file in &android.firmware {
            write_file(&root.path, &format!("{store}/{}", file.to), &file.data).map_err(failed)?;
        }
        write_file(
            &root.path,
            &format!("{}/{}", phone.var, phone.android_slot),
            format!("{}\n", android.slot.suffix()).as_bytes(),
        )
        .map_err(failed)?;
        if let Some(boot) = boot {
            write_file(&root.path, &format!("{}/{BOOT}", phone.var), boot).map_err(failed)?;
        }
        let text = serde_json::to_vec_pretty(&receipt).unwrap_or_default();
        write_file(&root.path, &format!("{}/{RECEIPT}", phone.var), &text).map_err(failed)?;
        sys::sync_filesystem(&File::open(&root.path).map_err(failed)?).map_err(failed)?;
    }
    use crate::guard::Disk;
    target.sync().and_then(|()| target.forget()).map_err(failed)?;
    let root = Mounted::new(target, image, true).map_err(failed)?;
    for file in &android.firmware {
        let data = fs::read(root.path.join(&store).join(&file.to)).map_err(failed)?;
        if sha256(&data) != file.sha256 {
            return Err(storage("firmware", format!("{} reads back wrong", file.to)));
        }
    }
    if let Some(digest) = boot_digest
        && sha256(&fs::read(root.path.join(&phone.var).join(BOOT)).map_err(failed)?) != digest
    {
        return Err(storage("firmware", "the boot image reads back wrong"));
    }
    log::line(&format!("place: {} files", android.firmware.len()));
    Ok(())
}
