// SPDX-License-Identifier: Apache-2.0
use super::*;

const T0: Duration = Duration::from_secs(1000);
const SURFACE: Key = [1; 32];
const PHONE: Key = [2; 32];

struct Box_ { dir: PathBuf, g: Grants }
impl Drop for Box_ {
    fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.dir); }
}
impl std::ops::Deref for Box_ {
    type Target = Grants;
    fn deref(&self) -> &Grants { &self.g }
}

fn set(v: &[&str]) -> HashSet<String> { v.iter().map(|s| s.to_string()).collect() }
fn keys(v: &[(&str, Key)]) -> Vec<(String, Key)> { v.iter().map(|(d, k)| (d.to_string(), *k)).collect() }
fn peer(key: Key, lock: Lock) -> Peer { Peer { key, lock } }
fn no(p: Problem) -> Decision { Decision::No(p) }

fn fresh() -> Box_ {
    static N: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
    let n = N.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!("borrow-grants-{}-{n}", std::process::id()));
    let g = Grants::open(dir.join("grants.json"));
    Box_ { dir, g }
}
/// On, signed in, Surface and phone are members.
fn ready() -> Box_ {
    let b = fresh();
    b.set_on(true);
    b.set_account("pc");
    b.set_members(&set(&["pc", "surface", "phone"]), T0);
    b.set_keys(&keys(&[("surface", SURFACE), ("phone", PHONE)]));
    b
}
fn give(g: &Grants, key: Key) {
    let p = g.begin_proof(&peer(key, Lock::Unsaid), T0).unwrap();
    g.finish_proof(p, T0).unwrap();
}
fn again(b: &Box_) -> Grants {
    let g = Grants::open(b.dir.join("grants.json"));
    g.set_on(true);
    g.set_account("pc");
    g
}

#[test]
fn nobody_until_everything_is_said() {
    let b = fresh();
    let p = peer(SURFACE, Lock::Unlocked);
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::Off));
    b.set_on(true);
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine));
    b.set_members(&set(&["pc", "surface"]), T0);
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine), "a list before the sign-in");
    b.set_account("pc");
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine), "keys before the list");
    b.set_members(&set(&["surface"]), T0);
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine), "a list this device isn't in says nothing");
    b.set_members(&set(&["pc", "surface"]), T0);
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NeedPassword));
}

#[test]
fn password_once_for_a_pair() {
    let b = ready();
    let p = peer(SURFACE, Lock::Unlocked);
    assert_eq!(b.allowed(&p, For::Connect, T0), no(Problem::NeedPassword));
    give(&b, SURFACE);
    assert_eq!(b.allowed(&p, For::Show, T0), Decision::Allowed);
    assert_eq!(b.allowed(&peer(PHONE, Lock::Unlocked), For::Show, T0), no(Problem::NeedPassword), "one pair only");
    let g = again(&b);
    g.set_members(&set(&["pc", "surface", "phone"]), T0);
    g.set_keys(&keys(&[("surface", SURFACE), ("phone", PHONE)]));
    assert_eq!(g.allowed(&p, For::Show, T0), Decision::Allowed, "kept over a restart");
    assert_eq!(std::fs::metadata(b.dir.join("grants.json")).unwrap().mode() & 0o777, 0o600);
    assert_eq!(g.devices(), vec![("phone".into(), false), ("surface".into(), true)]);
}

#[test]
fn viewer_must_be_unlocked() {
    let b = ready();
    give(&b, SURFACE);
    for (lock, connect, show) in [(Lock::Unsaid, true, false), (Lock::None, false, false), (Lock::Locked, false, false), (Lock::Unlocked, true, true)] {
        for (what, want) in [(For::Connect, connect), (For::Show, show)] {
            let d = b.allowed(&peer(SURFACE, lock), what, T0);
            assert_eq!(d, if want { Decision::Allowed } else { no(Problem::ViewerLocked) }, "{lock:?} {what:?}");
        }
    }
    let other = peer(PHONE, Lock::Locked);
    assert_eq!(b.allowed(&other, For::Show, T0), no(Problem::NeedPassword), "the password comes first");
}

#[test]
fn revoke_at_once_and_after_a_restart() {
    let b = ready();
    give(&b, SURFACE);
    let mut changed = b.changed();
    changed.borrow_and_update();
    b.revoke("surface").unwrap();
    assert!(changed.has_changed().unwrap(), "sessions are told");
    let p = peer(SURFACE, Lock::Unlocked);
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NeedPassword));
    let g = again(&b);
    g.set_members(&set(&["pc", "surface"]), T0);
    g.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(g.allowed(&p, For::Show, T0), no(Problem::NeedPassword));
}

#[test]
fn revoke_holds_when_it_cannot_be_stored() {
    let b = ready();
    give(&b, SURFACE);
    std::fs::remove_dir_all(&b.dir).unwrap();
    std::fs::write(&b.dir, b"in the way").unwrap();
    assert!(b.revoke("surface").is_err(), "the caller learns it");
    assert_eq!(b.allowed(&peer(SURFACE, Lock::Unlocked), For::Show, T0), no(Problem::NeedPassword));
    std::fs::remove_file(&b.dir).unwrap();
}

#[test]
fn a_password_check_from_before_is_worth_nothing() {
    let p = peer(SURFACE, Lock::Unsaid);
    let all = set(&["pc", "surface", "phone"]);
    // Revoked while the password was being checked.
    let b = ready();
    let proof = b.begin_proof(&p, T0).unwrap();
    b.revoke("surface").unwrap();
    assert_eq!(b.finish_proof(proof, T0), Err(Problem::NeedPassword));
    // Removed from the account and back.
    let proof = b.begin_proof(&p, T0).unwrap();
    b.set_members(&set(&["pc", "phone"]), T0);
    b.set_members(&all, T0);
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(b.finish_proof(proof, T0), Err(Problem::NeedPassword));
    // A new key.
    let proof = b.begin_proof(&p, T0).unwrap();
    b.set_keys(&keys(&[("surface", [9; 32])]));
    assert_eq!(b.finish_proof(proof, T0), Err(Problem::NotMine));
    // Switched off.
    let proof = b.begin_proof(&peer([9; 32], Lock::Unsaid), T0).unwrap();
    b.set_on(false);
    assert_eq!(b.finish_proof(proof, T0), Err(Problem::Off));
    assert!(b.devices().iter().all(|(_, granted)| !granted));
}

#[test]
fn only_a_member_that_needs_it_may_try_a_password() {
    let b = ready();
    assert_eq!(b.begin_proof(&peer([7; 32], Lock::Unsaid), T0).unwrap_err(), Problem::NotMine);
    give(&b, SURFACE);
    assert_eq!(b.begin_proof(&peer(SURFACE, Lock::Unsaid), T0).unwrap_err(), Problem::Protocol, "a second Prove");
}

#[test]
fn a_removed_device_is_out_for_good() {
    let b = ready();
    give(&b, SURFACE);
    let mut changed = b.changed();
    changed.borrow_and_update();
    b.set_members(&set(&["pc", "phone"]), T0);
    assert!(changed.has_changed().unwrap());
    let p = peer(SURFACE, Lock::Unlocked);
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine));
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine), "an old offer of a removed device");
    b.set_members(&set(&["pc", "surface", "phone"]), T0);
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NeedPassword), "it joined again, or an old list came back");
}

#[test]
fn removed_while_this_computer_was_off() {
    let b = ready();
    give(&b, SURFACE);
    let g = again(&b);
    g.set_members(&set(&["pc", "phone"]), T0);
    g.set_members(&set(&["pc", "surface", "phone"]), T0);
    g.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(g.allowed(&peer(SURFACE, Lock::Unlocked), For::Show, T0), no(Problem::NeedPassword));
}

#[test]
fn another_account_or_none() {
    let b = ready();
    give(&b, SURFACE);
    let p = peer(SURFACE, Lock::Unlocked);
    let phone = b.begin_proof(&peer(PHONE, Lock::Unsaid), T0).unwrap();
    b.set_account("");
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine));
    b.set_account("pc");
    b.set_members(&set(&["pc", "surface"]), T0);
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NeedPassword), "a sign-in ends what the last one gave");
    b.set_members(&set(&["pc", "surface", "phone"]), T0);
    b.set_keys(&keys(&[("phone", PHONE)]));
    assert_eq!(b.finish_proof(phone, T0), Err(Problem::NeedPassword), "nor what it was checking");
}

#[test]
fn keys_that_do_not_belong() {
    let b = ready();
    give(&b, SURFACE);
    let p = peer(SURFACE, Lock::Unlocked);
    b.set_keys(&keys(&[("stranger", [5; 32]), ("pc", [6; 32])]));
    assert_eq!(b.allowed(&peer([5; 32], Lock::Unlocked), For::Show, T0), no(Problem::NotMine));
    assert_eq!(b.allowed(&peer([6; 32], Lock::Unlocked), For::Show, T0), no(Problem::NotMine), "this device itself");
    b.set_keys(&keys(&[("phone", SURFACE)]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine), "two devices with one key: neither");
    b.set_keys(&keys(&[("phone", PHONE), ("surface", [9; 32])]));
    assert_eq!(b.allowed(&p, For::Show, T0), no(Problem::NotMine), "the old key");
    assert_eq!(b.allowed(&peer([9; 32], Lock::Unlocked), For::Show, T0), no(Problem::NeedPassword), "a new key proves itself");
    assert_eq!(b.device(&PHONE, T0).as_deref(), Some("phone"));
    assert_eq!(b.device(&SURFACE, T0), None);
}

#[test]
fn an_offer_that_ran_out_changes_nothing() {
    let b = ready();
    give(&b, SURFACE);
    b.set_keys(&[]);
    assert_eq!(b.allowed(&peer(SURFACE, Lock::Unlocked), For::Show, T0), Decision::Allowed);
}

#[test]
fn time_only_counts_since_connect_sync_spoke() {
    let b = ready();
    give(&b, SURFACE);
    let p = peer(SURFACE, Lock::Unlocked);
    let late = T0 + MEMBERS_MAX_AGE;
    assert_eq!(b.allowed(&p, For::Show, late), Decision::Allowed);
    assert_eq!(b.allowed(&p, For::Show, late + Duration::from_millis(1)), no(Problem::NotMine));
    assert_eq!(b.allowed(&p, For::Show, T0 - Duration::from_secs(1)), no(Problem::NotMine), "a time from before the list");
    b.set_members(&set(&["pc", "surface", "phone"]), late + Duration::from_secs(5));
    assert_eq!(b.allowed(&p, For::Show, late + Duration::from_secs(5)), Decision::Allowed);
    let a = boottime();
    assert!(boottime() >= a && a > Duration::ZERO);
}

#[test]
fn no_wake_up_when_nothing_changed() {
    let b = ready();
    let mut changed = b.changed();
    changed.borrow_and_update();
    b.set_on(true);
    b.set_account("pc");
    b.set_members(&set(&["pc", "surface", "phone"]), T0 + Duration::from_secs(300));
    b.set_keys(&keys(&[("surface", SURFACE)]));
    assert!(!changed.has_changed().unwrap());
}

#[test]
fn a_file_somebody_else_could_write_is_not_believed() {
    use std::os::unix::fs::PermissionsExt;
    let b = ready();
    give(&b, SURFACE);
    let file = b.dir.join("grants.json");
    let good = std::fs::read(&file).unwrap();
    let granted = |g: &Grants| {
        g.set_members(&set(&["pc", "surface"]), T0);
        g.set_keys(&keys(&[("surface", SURFACE)]));
        g.allowed(&peer(SURFACE, Lock::Unlocked), For::Show, T0) == Decision::Allowed
    };
    assert!(granted(&again(&b)));
    std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o666)).unwrap();
    assert!(!granted(&again(&b)));
    for text in [&b"{"[..], b"", b"{\"v\":2,\"me\":\"pc\",\"pairs\":{}}", b"\xff\xfe"] {
        std::fs::remove_file(&file).unwrap();
        std::fs::write(&file, text).unwrap();
        assert!(!granted(&Grants::open(file.clone())));
    }
    let real = b.dir.join("real");
    std::fs::write(&real, good).unwrap();
    std::fs::remove_file(&file).unwrap();
    std::os::unix::fs::symlink(&real, &file).unwrap();
    assert!(!granted(&again(&b)), "a link");
}
