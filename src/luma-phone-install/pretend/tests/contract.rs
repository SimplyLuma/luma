// SPDX-License-Identifier: Apache-2.0
//! The pretend phone keeps the contract. The real helper has to pass the same
//! list in its VM.

use luma_phone_install::chunks::ChunkList;
use luma_pretend_phone::bench::{Bench, Release, block_on};
use luma_pretend_phone::contract::{Contract, Material, Pieces};
use luma_pretend_phone::{Make, Phone};

#[test]
fn the_pretend_phone_keeps_the_contract() {
    let r = Release::new(1 << 20, 128 << 10, |_| ());
    let pieces = |name: &str| {
        let list: ChunkList = serde_json::from_slice(&r.files[&format!("{name}.chunks.json")]).expect("list");
        Pieces::new(list, &r.files[&format!("{name}.img.zst")])
    };
    let m = Material { image: pieces("luma-aarch64"), boot: pieces("boot-google-tokay") };
    let mut p = Phone::new(Make::pixel_9(), "PRETEND0001").unlocked();
    p.start_helper();
    let b = Bench::new(&r, p);
    let mut c = Contract::new(&b);
    let end = block_on(async {
        let serial = c.open().await?;
        c.first_half(&m, &serial).await?;
        b.phones.borrow_mut()[0].start_helper();
        c.open().await?;
        c.second_half(&m, &serial).await
    });
    assert_eq!(c.wrong, [String::new(); 0], "after {} questions: {end:?}", c.asked);
    end.expect("the whole list");
}

#[test]
fn the_pretend_luma_answers_during_its_first_start() {
    let r = Release::new(200_000, 128 << 10, |_| ());
    let b = Bench::new(&r, Phone::new(Make::pixel_9(), "PRETEND0001"));
    let out = b.run(r.options());
    assert!(matches!(out, luma_phone_install::words::Outcome::Installed { .. }), "{out:?}");
    let mut c = Contract::new(&b);
    let end = block_on(async {
        let serial = c.open().await?;
        c.first_start(&serial).await
    });
    assert_eq!(c.wrong, [String::new(); 0], "after {} questions: {end:?}", c.asked);
    end.expect("the whole list");
}
