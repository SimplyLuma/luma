// SPDX-License-Identifier: Apache-2.0
//! An edit in place that was cut off, and the file as it is found afterwards.
use super::*;

const ME: PeerKey = PeerKey([7; 32]);
struct Disk(PathBuf);
impl Drop for Disk { fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); } }
impl Disk {
    fn new(n: &str) -> Disk {
        let p = std::env::temp_dir().join(format!("save-{n}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        std::fs::write(p.join("a.txt"), "the old one").unwrap();
        let long_ago = Timespec { tv_sec: 1_700_000_000, tv_nsec: 5 };
        rfs::utimensat(rfs::CWD, p.join("a.txt"), &Timestamps { last_access: long_ago, last_modification: long_ago }, AtFlags::empty()).unwrap();
        Disk(p)
    }
    fn volume(&self) -> Arc<Volume> { Arc::new(Volume::new(&self.0, String::new(), 0).unwrap()) }
    /// Half an edit, and the process is gone.
    fn cut(&self) -> Save {
        let v = self.volume();
        let mut s = Save::begin(&v, ME, 1, 9, &b"a.txt".to_vec(), false, None, None, 0).unwrap();
        assert!(matches!(s.apply(Op { seq: 1, what: What::Data { off: 0, len: 3 } }, b"NEW"), Rsp::Done { .. }));
        assert_eq!(self.text(), "NEW old one");
        s
    }
    fn text(&self) -> String { std::fs::read_to_string(self.0.join("a.txt")).unwrap() }
    fn notes(&self) -> usize { std::fs::read_dir(self.0.join(KEPT).join("saves")).unwrap().count() }
    fn versions(&self) -> u64 { keep::size(&self.0.join(KEPT)) }
}
/// The time of the file is later than the edit's last word, as after a while.
fn later(p: PathBuf, secs: i64) {
    let t = Timespec { tv_sec: (clock() / 1_000_000_000) as i64 + secs, tv_nsec: 0 };
    rfs::utimensat(rfs::CWD, p, &Timestamps { last_access: t, last_modification: t }, AtFlags::empty()).unwrap();
}

#[test]
fn goes_back_when_nobody_touched_it() {
    let d = Disk::new("back");
    std::mem::forget(d.cut());
    let mut s = d.volume().recover();
    assert_eq!((s.len(), d.text().as_str()), (1, "the old one"));
    s[0].let_go();
    assert_eq!((d.text().as_str(), d.notes()), ("the old one", 0));
    assert_eq!(jail::stat_fd(File::open(d.0.join("a.txt")).unwrap()).unwrap().mtime, (1_700_000_000, 5));
}
#[test]
fn written_to_since() {
    let d = Disk::new("since");
    std::mem::forget(d.cut());
    std::fs::write(d.0.join("a.txt"), "newer work").unwrap();
    later(d.0.join("a.txt"), 60);
    assert!(d.volume().recover().is_empty());
    assert_eq!((d.text().as_str(), d.notes()), ("newer work", 0));
    assert!(d.versions() > 0, "what was put away is kept");
}
#[test]
fn another_file_in_its_place() {
    let d = Disk::new("place");
    std::mem::forget(d.cut());
    std::fs::write(d.0.join("b"), "newer work").unwrap();
    std::fs::rename(d.0.join("b"), d.0.join("a.txt")).unwrap(); // as most apps save, at once
    assert!(d.volume().recover().is_empty());
    assert_eq!((d.text().as_str(), d.notes()), ("newer work", 0));
    assert!(d.versions() > 0);
}
#[test]
fn deleted_since() {
    let d = Disk::new("deleted");
    std::mem::forget(d.cut());
    std::fs::remove_file(d.0.join("a.txt")).unwrap();
    assert!(d.volume().recover().is_empty() && !d.0.join("a.txt").exists());
}
#[test]
fn changed_here_while_it_waits() {
    let d = Disk::new("waits");
    let mut s = d.cut();
    std::fs::write(d.0.join("a.txt"), "newer work").unwrap();
    later(d.0.join("a.txt"), 60);
    s.let_go();
    assert_eq!((d.text().as_str(), d.notes()), ("newer work", 0));
    assert!(d.versions() > 0);
}
#[test]
fn an_orderly_end() {
    let d = Disk::new("end");
    let mut s = d.cut();
    s.let_go();
    assert_eq!((d.text().as_str(), d.notes()), ("the old one", 0));
}
/// The finished edit has the app's time, also when the end was cut off just before.
#[test]
fn finished() {
    let d = Disk::new("finished");
    let mut s = d.cut();
    assert!(matches!(s.apply(Op { seq: 2, what: What::Time((1_800_000_000, 0)) }, &[]), Rsp::Done { .. }));
    assert!(matches!(s.apply(Op { seq: 3, what: What::Finish { sync: false } }, &[]), Rsp::Done { .. }));
    assert_eq!((d.text().as_str(), jail::stat_fd(File::open(d.0.join("a.txt")).unwrap()).unwrap().mtime), ("NEW old one", (1_800_000_000, 0)));
    assert!(d.versions() > 0);
}
