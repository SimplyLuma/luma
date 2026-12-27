// SPDX-License-Identifier: Apache-2.0
//! Asks a helper over USB what tests/contract.rs asks the pretend one.

use luma_phone_install::chunks::ChunkList;
use luma_phone_install::host::{Usb, UsbError};
use luma_pretend_phone::contract::{Contract, Material, Pieces};
use std::path::Path;
use std::process::ExitCode;
use std::time::Duration;

fn pieces(dir: &Path, name: &str) -> Result<Pieces, String> {
    let read = |f: String| std::fs::read(dir.join(&f)).map_err(|e| format!("{f}: {e}"));
    let list: ChunkList = serde_json::from_slice(&read(format!("{name}.chunks.json"))?).map_err(|e| e.to_string())?;
    let file = read(list.file.clone())?;
    Ok(Pieces::new(list, &file))
}

/// Until the phone is there, or gone.
async fn wait(usb: &impl Usb, there: bool) -> Result<(), UsbError> {
    for _ in 0..600 {
        if usb.phones().await?.is_empty() != there {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    Err(UsbError::Timeout)
}

pub fn ask<U: Usb<Bytes = Vec<u8>>>(dir: &Path, usb: &U) -> ExitCode {
    let mut c = Contract::new(usb);
    let end = if dir == Path::new("first-start") {
        pollster::block_on(async {
            wait(usb, true).await?;
            let serial = c.open().await?;
            c.first_start(&serial).await
        })
    } else {
        match helper(dir, usb, &mut c) {
            Ok(end) => end,
            Err(e) => {
                eprintln!("{e}");
                return ExitCode::from(2);
            }
        }
    };
    for w in &c.wrong {
        println!("wrong: {w}");
    }
    println!("contract: {} questions, {} wrong answers, end {end:?}", c.asked, c.wrong.len());
    if c.wrong.is_empty() && end.is_ok() { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}

fn helper<U: Usb<Bytes = Vec<u8>>>(dir: &Path, usb: &U, c: &mut Contract<'_, U>) -> Result<Result<(), UsbError>, String> {
    let m = Material { image: pieces(dir, "luma-aarch64")?, boot: pieces(dir, "boot-google-tokay")? };
    Ok(pollster::block_on(async {
        wait(usb, true).await?;
        let serial = c.open().await?;
        c.first_half(&m, &serial).await?;
        println!("restart the helper");
        usb.close().await;
        wait(usb, false).await?;
        wait(usb, true).await?;
        c.open().await?;
        c.second_half(&m, &serial).await
    }))
}
