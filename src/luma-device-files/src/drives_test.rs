// SPDX-License-Identifier: Apache-2.0
//! udev's words for real kinds of drives. The internal disks, LVM and loop records are taken from a machine, with made-up
//! numbers in place of serials; the USB ones follow `udevadm info` output from public reports.
use super::*;
use std::collections::BTreeSet;

fn props(s: &str) -> HashMap<String, String> { s.split_whitespace().filter_map(|l| l.split_once('=')).map(|(k, v)| (k.into(), v.replace("\\x20", " ").into())).collect() }
fn facts(node: &str, gb: f64, own: &str, usb: &str, top: &str) -> Facts {
    Facts { node: node.into(), size: (gb * 1e9) as u64, own: props(own), usb: props(usb), top: top.split_whitespace().map(|s| s.replace("\\x20", " ")).collect::<BTreeSet<_>>(),
            removable: !usb.is_empty(), at: format!("/run/media/maya/{node}"), ..Default::default() }
}
const ME: &[&str] = &["maya", "Maya Fields"];
const DATA: &str = "ID_FS_USAGE=filesystem ID_PART_ENTRY_TYPE=ebd0a0a2-b9e5-4433-87c0-68b6b72699c7";
const T7: &str = "ID_VENDOR=Samsung ID_MODEL=PSSD_T7 ID_VENDOR_ID=04e8 ID_MODEL_ID=4001 ID_USB_INTERFACES=:080650:080662:";
fn disk(uuid: &str) -> String { format!("{DATA} ID_BUS=usb ID_FS_TYPE=exfat ID_FS_UUID={uuid}") }
fn c(f: &Facts) -> Class { class(f, ME) }

#[test]
fn storage() {
    for (what, f) in [
        ("an external SSD", facts("sda1", 1000., &disk("6A2B-11C0"), T7, "Films Photos")),
        ("a USB stick", facts("sdb1", 64., &format!("{DATA} ID_BUS=usb ID_FS_TYPE=vfat ID_FS_UUID=1C9E-0A44"), "ID_VENDOR=SanDisk ID_MODEL=Ultra_Fit ID_VENDOR_ID=0781 ID_USB_INTERFACES=:080650:", "")),
        ("a second disk inside", facts("nvme1n1p1", 2000., "ID_FS_USAGE=filesystem ID_FS_TYPE=btrfs ID_FS_UUID=5c1f0e52-9a43-4c0e-8f0b-2a4be0a7d001 ID_PART_ENTRY_TYPE=0fc63daf-8483-4772-8e79-3d69d8477de4 ID_MODEL=WD_BLACK_SN850X", "", "Games")),
        ("LVM on top of a disk", facts("dm-3", 4000., "ID_FS_USAGE=filesystem ID_FS_TYPE=xfs ID_FS_UUID=f02e03ef-32dc-4848-b5b1-c6ad05ea7921 DM_NAME=big-store DM_LV_NAME=store DM_VG_NAME=big", "", "")),
        ("RAID", facts("md127", 8000., "ID_FS_USAGE=filesystem ID_FS_TYPE=ext4 ID_FS_UUID=0b9bfbd0-7f5d-4f3e-a4c2-68e5d1f0a001 MD_LEVEL=raid1 MD_NAME=nas:0", "", "lost+found")),
        ("a camera's card in a card reader", facts("sdc1", 128., &disk("3233-6331"), "ID_VENDOR=Generic ID_MODEL=STORAGE_DEVICE ID_VENDOR_ID=05e3 ID_USB_INTERFACES=:080650:", "DCIM MISC")),
        ("a card in the slot", facts("mmcblk0p1", 256., "ID_FS_USAGE=filesystem ID_FS_TYPE=exfat ID_FS_UUID=A1B2-C3D4 ID_DRIVE_FLASH_SD=1 ID_NAME=SN256", "", "DCIM")),
        ("a Steam Deck's card in a reader", facts("sdd1", 512., &format!("{DATA} ID_FS_TYPE=ext4 ID_FS_UUID=77777777-1111-4222-8333-444444444444"), "ID_VENDOR=Realtek ID_MODEL=USB3.0-CRW ID_VENDOR_ID=0bda ID_USB_INTERFACES=:080650:", "lost+found steamapps")),
        ("this person's own Windows", facts("nvme0n1p3", 900., "ID_FS_USAGE=filesystem ID_FS_TYPE=ntfs ID_FS_UUID=01D9A0B1C2D3E4F5", "", "Windows Users Program\\x20Files Users/Maya Users/Public Users/Default")),
        ("a copy of this person's own home", facts("sda1", 1000., &disk("6A2B-11C3"), T7, "maya person/maya Films")),
        ("a backup that has a Users folder", facts("sda1", 1000., &disk("6A2B-11C1"), T7, "Users Users/sam")),
        ("a drive with Android folders from a card", facts("sda1", 64., &disk("6A2B-11C2"), "ID_VENDOR=Kingston ID_MODEL=DataTraveler ID_VENDOR_ID=0951 ID_USB_INTERFACES=:080650:", "Android DCIM LOST.DIR")),
    ] { assert_eq!(c(&f), Class::Storage, "{what}"); }
}

#[test]
fn not_by_itself() {
    use Why::*;
    let mut nas = facts("", 4000., "", "", "Films"); nas.mounted_as = "cifs".into();
    for (what, f, why) in [
        ("a phone as USB drive, debugging on", facts("sdb", 32., &disk("1234-5678"), "ID_VENDOR=Linux ID_MODEL=File-CD_Gadget ID_VENDOR_ID=1bbb ID_USB_INTERFACES=:080650:ff4201:", "DCIM"), Gadget),
        ("a phone as USB drive, by its maker", facts("sdb", 32., &disk("1234-5678"), "ID_VENDOR=Google ID_VENDOR_ID=18d1 ID_USB_INTERFACES=:080650:", ""), Gadget),
        ("an old phone nobody knows", facts("sdb", 16., &disk("1234-5679"), "ID_VENDOR=ACME ID_VENDOR_ID=3333 ID_USB_INTERFACES=:080650:", "Alarms Android DCIM LOST.DIR Music"), Gadget),
        ("a Kindle", facts("sdb1", 27., &disk("0000-1949"), "ID_VENDOR=Kindle ID_MODEL=Internal_Storage ID_VENDOR_ID=1949 ID_USB_INTERFACES=:080650:", "documents system"), Gadget),
        ("a music player", facts("sdb", 8., &disk("4321-0001"), "ID_VENDOR=SanDisk ID_MODEL=Sansa_Clip+ ID_VENDOR_ID=0781 ID_MEDIA_PLAYER=sandisk_sansa-clip+ ID_USB_INTERFACES=:080650:", "MUSIC"), Gadget),
        ("a camera with a sound part", facts("sdb1", 64., &disk("4321-0002"), "ID_VENDOR=ACTION ID_VENDOR_ID=4444 ID_USB_INTERFACES=:080650:0e0100:010100:", "DCIM"), Gadget),
        ("a Steam Deck on the cable", facts("sdb1", 512., &disk("4321-0003"), "ID_VENDOR=Valve ID_VENDOR_ID=28de ID_USB_INTERFACES=:080650:", ""), Gadget),
        ("a Luma installer stick", facts("sda", 32., "ID_BUS=usb ID_FS_USAGE=filesystem ID_FS_TYPE=iso9660 ID_FS_LABEL=Luma-Live ID_FS_UUID=2026-12-28-04-00-00-00", T7, "LiveOS EFI images"), Installer),
        ("a Windows installer stick", facts("sda1", 32., &format!("{DATA} ID_FS_TYPE=vfat ID_FS_LABEL=ESD-USB ID_FS_UUID=9E9E-0001"), T7, "bootmgr sources efi setup.exe"), Installer),
        ("Ventoy", facts("sda1", 64., &format!("{DATA} ID_FS_TYPE=exfat ID_FS_LABEL=Ventoy ID_FS_UUID=9E9E-0002"), T7, "luma.iso"), Installer),
        ("a disc", facts("sr0", 4.7, "ID_CDROM=1 ID_FS_USAGE=filesystem ID_FS_TYPE=udf ID_FS_UUID=5a5a5a5a00000000", "", "VIDEO_TS"), Disc),
        ("an ISO that was opened", facts("loop7", 3., "ID_FS_USAGE=filesystem ID_FS_TYPE=iso9660 ID_FS_UUID=2025-01-01-00-00-00-00", "", ""), Image),
        ("a disk image that was opened", facts("loop3", 60., "ID_FS_USAGE=filesystem ID_FS_TYPE=ext4 ID_FS_LABEL=luma-depot ID_FS_UUID=8380f56b-b1e0-4a6d-ac96-13b6821fe358", "", ""), Image),
        ("somebody else's Windows", facts("sda3", 500., &format!("{DATA} ID_FS_TYPE=ntfs ID_FS_UUID=01D9A0B1C2D3E4F6"), T7, "Windows Users Users/Sam Users/Public"), OtherSystem),
        ("a family's Windows: one of them is me", facts("sda3", 500., &format!("{DATA} ID_FS_TYPE=ntfs ID_FS_UUID=01D9A0B1C2D3E4F7"), T7, "Windows Users Users/Sam Users/maya"), OtherSystem),
        ("another Linux", facts("nvme1n1p2", 500., "ID_FS_USAGE=filesystem ID_FS_TYPE=ext4 ID_FS_UUID=11111111-2222-4333-8444-555555555555", "", "etc usr home home/deck"), OtherSystem),
        ("a disk that was somebody's /home", facts("sdb1", 2000., "ID_FS_USAGE=filesystem ID_FS_TYPE=ext4 ID_FS_UUID=11111111-2222-4333-8444-555555555556", "", "lost+found sam person/sam"), OtherSystem),
        ("a /home of several, one of them me", facts("sdb1", 2000., "ID_FS_USAGE=filesystem ID_FS_TYPE=ext4 ID_FS_UUID=11111111-2222-4333-8444-555555555557", "", "sam maya person/sam person/maya"), OtherSystem),
        ("a NAS that is mounted here", nas, Network),
    ] { assert_eq!(c(&f), Class::Off(why), "{what}"); }
}

#[test]
fn parts_of_something_else() {
    let mut root = facts("dm-0", 997., "ID_FS_USAGE=filesystem ID_FS_TYPE=xfs ID_FS_UUID=f02e03ef-32dc-4848-b5b1-c6ad05ea7922", "", ""); root.at = "/".into();
    let mut empty = facts("sde", 0., "ID_BUS=usb ID_MODEL=SD_Reader", "ID_VENDOR_ID=05e3 ID_USB_INTERFACES=:080650:", ""); empty.at = String::new();
    for f in [root, empty,
        facts("sda2", 1000., "ID_FS_TYPE=LVM2_member ID_FS_USAGE=raid ID_FS_UUID=x", "", ""), facts("sdb", 4000., "ID_FS_TYPE=linux_raid_member ID_FS_USAGE=raid", "", ""),
        facts("nvme0n1p1", 0.1, "ID_FS_USAGE=filesystem ID_FS_TYPE=vfat ID_FS_UUID=AAAA-0001 ID_PART_ENTRY_TYPE=c12a7328-f81f-11d2-ba4b-00a0c93ec93b", "", "EFI"),
        facts("nvme0n1p4", 0.8, "ID_FS_USAGE=filesystem ID_FS_TYPE=ntfs ID_FS_UUID=01D9 ID_PART_ENTRY_TYPE=de94bba4-06d1-4d40-a16a-bfd50179d6ac", "", ""),
        facts("sda2", 16., "ID_FS_USAGE=other ID_FS_TYPE=swap", "", ""), facts("zram0", 8., "ID_FS_USAGE=other ID_FS_TYPE=swap", "", "")] { assert_eq!(c(&f), Class::Part, "{}", f.node); }
}

#[test]
fn the_same_drive_everywhere() {
    let mut b = Book::default();
    let day = 86400;
    let a = facts("sda1", 1000., &disk("6A2B-11C0"), T7, "Films");
    let (l, tell) = b.look(1, &[a.clone()], ME);
    assert!(l[0].shared && l[0].name == "Samsung PSSD T7" && tell.len() == 1, "{l:?}");
    // Another port, another node, another reader: the same drive, and no second notification.
    let mut z = a.clone(); z.node = "sdf1".into(); z.usb.insert("ID_VENDOR_ID".into(), "0bda".into());
    let (m, tell) = b.look(2, &[z], ME);
    assert!(m.len() == 1 && m[0].id == l[0].id && m[0].name == l[0].name && tell.is_empty());
    // Pulled out: grey for 30 days, then gone.
    let (m, _) = b.look(3, &[], ME);
    assert!(!m[0].here && m[0].name == l[0].name);
    assert_eq!(b.look(2 + 30 * day, &[], ME).0.len(), 0);
}

/// Nobody knows whose a disk is before it was opened here: until then it isn't offered.
#[test]
fn unopened_is_nobodys() {
    let mut b = Book::default();
    let inside = |at: &str, top: &str| { let mut f = facts("sdb3", 900., "ID_FS_USAGE=filesystem ID_FS_TYPE=ntfs ID_FS_UUID=01D9A0B1C2D3E4F8", "", top); f.at = at.into(); f };
    let l = b.look(1, &[inside("", "")], ME).0;
    assert!(!l[0].looked && l[0].off.is_none());
    let l = b.look(2, &[inside("/run/media/maya/x", "Windows Users Users/Sam")], ME).0;
    assert!(l[0].looked && !l[0].shared && l[0].off == Some(Why::OtherSystem));
    let l = b.look(3, &[inside("", "")], ME).0;
    assert!(!l[0].shared && l[0].off == Some(Why::OtherSystem), "closed again it is still somebody else's");
    b.set(&l[0].id.clone(), true);
    assert!(b.look(4, &[inside("/run/media/maya/x", "Windows Users Users/Sam")], ME).0[0].shared);
}

#[test]
fn what_the_person_said_stays() {
    let mut b = Book::default();
    let t7 = facts("sda1", 1000., &disk("6A2B-11C0"), T7, "");
    let kindle = facts("sdb1", 27., &disk("0000-1949"), "ID_VENDOR=Kindle ID_VENDOR_ID=1949 ID_USB_INTERFACES=:080650:", "");
    let all = [t7, kindle];
    let l = b.look(1, &all, ME).0;
    assert!(l[0].shared && !l[1].shared && l[1].off == Some(Why::Gadget));
    b.set(&l[0].id, false); b.set(&l[1].id, true);
    let mut b: Book = serde_json::from_str(&serde_json::to_string(&b).unwrap()).unwrap();
    for t in [2, 90 * 86400, 900 * 86400] { let l = b.look(t, &all, ME).0; assert!(!l[0].shared && l[1].shared, "at {t}"); }
}

#[test]
fn locks_and_several_disks() {
    let mut b = Book::default();
    let lock = "ID_FS_TYPE=crypto_LUKS ID_FS_USAGE=crypto ID_FS_UUID=99999999-aaaa-4bbb-8ccc-dddddddddddd";
    let mut shut = facts("sda1", 2000., lock, T7, ""); shut.at = String::new();
    let l = b.look(1, &[shut], ME).0;
    assert!(l[0].locked && !l[0].shared);
    let mut open = facts("dm-4", 2000., "ID_FS_USAGE=filesystem ID_FS_TYPE=ext4 ID_FS_UUID=12121212-3434-4565-8787-909090909090 ID_FS_LABEL=Papers", T7, "");
    open.below = vec![props(lock)];
    let (m, tell) = b.look(2, &[open.clone()], ME);
    assert!(m.len() == 1 && m[0].id == l[0].id && m[0].shared && m[0].name == "Papers" && tell.len() == 1, "{m:?}");
    // Locked again, it isn't shared, and keeps its name.
    let mut shut = facts("sda1", 2000., lock, T7, ""); shut.at = String::new();
    let m = b.look(3, &[shut], ME).0;
    assert!(m[0].locked && !m[0].shared && m[0].name == "Papers");
    // Btrfs over two disks is one drive; two copies of one disk are two.
    let two = |n: &str, sub: &str, at: &str| { let mut f = facts(n, 8000., &format!("ID_FS_USAGE=filesystem ID_FS_TYPE=btrfs ID_FS_UUID=abababab-0000-4000-8000-000000000001 ID_FS_LABEL=Tank ID_FS_UUID_SUB={sub}"), "", ""); f.at = at.into(); f };
    let m = Book::default().look(1, &[two("sdb", "1", ""), two("sdc", "2", "/run/media/maya/Tank")], ME).0;
    assert!(m.len() == 1 && m[0].at.ends_with("Tank") && m[0].looked && m[0].node == "sdc", "{m:?}");
    let copy = |n: &str| facts(n, 64., &format!("{} ID_FS_LABEL=Stick ID_SERIAL_SHORT={n}", disk("5555-6666")), "ID_VENDOR_ID=0781 ID_USB_INTERFACES=:080650:", "");
    let m = Book::default().look(1, &[copy("sdb1"), copy("sdc1")], ME).0;
    assert_eq!(m.iter().map(|d| d.name.as_str()).collect::<Vec<_>>(), ["Stick", "Stick 2"]);
}

#[test]
fn names() {
    assert_eq!(name(&facts("sdc1", 128., &disk("3233-6331"), "ID_VENDOR=Generic ID_MODEL=STORAGE_DEVICE", "")), "128 GB drive");
    assert_eq!(name(&facts("sda1", 2000., "ID_FS_LABEL=Family\\x20photos", T7, "")), "Family photos");
    assert_eq!(name(&facts("nvme1n1p1", 2000., "ID_MODEL=WD_BLACK_SN850X", "", "")), "WD BLACK SN850X");
    // A built-in drive makes no notification.
    assert!(Book::default().look(1, &[facts("nvme1n1p1", 2000., "ID_FS_USAGE=filesystem ID_FS_TYPE=ext4 ID_FS_UUID=5c1f0e52-9a43-4c0e-8f0b-2a4be0a7d002", "", "")], ME).1.is_empty());
}
