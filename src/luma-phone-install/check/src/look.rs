// SPDX-License-Identifier: Apache-2.0
//! The first look: which phone, start the helper from memory, ask it, restart.

use crate::ask::Ask;
use luma_phone_wire::{Seen, Usb, UsbError, Wire, WireError};
use std::time::Duration;

/// The one image that may be started.
#[derive(Clone)]
pub struct Helper {
    pub product: String,
    pub sha256: String,
    pub data: Vec<u8>,
}

/// What the program shows and asks while it runs.
pub trait Person {
    fn say(&self, text: &str);
    /// Waits until the person has looked at the phone.
    fn pause(&self, text: &str);
    fn sleep(&self, time: Duration);
    fn now(&self) -> Duration;
}

/// Why it ended early. Nothing on the phone was changed in any of these cases.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Stop(pub String);

#[derive(Clone, Debug, Default)]
pub struct Report {
    pub lines: Vec<(&'static str, String)>,
    pub log: String,
    /// The helper started and said that it could install.
    pub good: bool,
    secret: String,
}

const COMES_BACK: Duration = Duration::from_secs(90);

pub const NEEDS: &str = "\
This needs a phone whose bootloader is ALREADY unlocked. It does not unlock one:
unlocking erases everything on the phone.
A phone with Luma or anything else on it stays as it is. The helper runs from
memory only; a restart brings back what was there.";

impl Report {
    /// Never the serial number, and nothing that looks like a number of the
    /// phone or its owner.
    pub fn clean(&self, text: &str) -> String {
        let mut text: String = text.chars().map(|c| if c == ' ' || c.is_ascii_graphic() { c } else { '?' }).collect();
        if self.secret.len() > 3 {
            text = text.replace(&self.secret, "(serial)");
        }
        text.split(' ').map(hide).collect::<Vec<_>>().join(" ")
    }

    fn add(&mut self, name: &'static str, value: &str) {
        let value: String = self.clean(value).chars().take(200).collect();
        self.lines.push((name, if value.trim().is_empty() { "no answer".into() } else { value }));
    }

    pub fn text(&self) -> String {
        let mut out = String::from("First look at a phone for Luma. Nothing was written to it.\n\n");
        for (name, value) in &self.lines {
            out.push_str(&format!("{name:<22}{value}\n"));
        }
        if !self.log.is_empty() {
            out.push_str("\nThe helper's own log:\n");
            for line in self.log.lines().take(400) {
                out.push_str(&format!("  {}\n", self.clean(line)));
            }
        }
        out
    }
}

/// An IMEI, a card number or a hardware address, whole or inside a word.
fn hide(word: &str) -> String {
    let address = |s: &str| {
        let parts: Vec<_> = s.split([':', '-']).collect();
        parts.len() == 6 && parts.iter().all(|p| p.len() == 2 && p.bytes().all(|b| b.is_ascii_hexdigit()))
    };
    if address(word.trim_matches(|c: char| !c.is_ascii_hexdigit())) {
        return "(address)".into();
    }
    let (mut out, mut digits) = (String::new(), String::new());
    for c in word.chars().chain(['\0']) {
        if c.is_ascii_digit() {
            digits.push(c);
            continue;
        }
        out.push_str(if (14..=20).contains(&digits.len()) { "(number)" } else { &digits });
        digits.clear();
        if c != '\0' {
            out.push(c);
        }
    }
    out
}

fn stop<T>(why: impl Into<String>) -> Result<T, Stop> {
    Err(Stop(why.into()))
}

fn trouble(e: WireError) -> Stop {
    Stop(match e {
        WireError::Usb(UsbError::Denied(why)) => format!("The computer doesn't let this program at the phone ({why}). Close other programs that use it, and try again."),
        WireError::Usb(UsbError::Gone) | WireError::Left => "The phone went away. Check the cable, and start again.".into(),
        WireError::Usb(UsbError::Timeout) => "The phone doesn't answer. Hold Power for 15 seconds, open the Fastboot screen and start again.".into(),
        WireError::Usb(UsbError::Other(why)) | WireError::Nonsense(why) => format!("The phone's answer makes no sense ({why})."),
        WireError::Refused(why) => format!("The phone refused: {why}."),
    })
}

async fn only_one<U: Usb>(usb: &U, person: &impl Person) -> Result<Seen, Stop> {
    let mut asked = false;
    for _ in 0..600 {
        let mut all = usb.phones().await.map_err(|e| trouble(e.into()))?;
        match all.len() {
            1 => return Ok(all.remove(0)),
            0 if !asked => {
                person.say("Waiting for the phone. Turn it off, hold Volume Down and press Power until the Fastboot screen appears, then connect the cable.");
                asked = true;
            }
            0 => (),
            _ => return stop("Two phones are connected. Leave only the one this is about, and start again."),
        }
        person.sleep(Duration::from_secs(1));
    }
    stop("No phone was found.")
}

async fn value<U: Usb>(wire: &Wire<'_, U>, ask: Ask) -> Result<Option<String>, Stop> {
    wire.get(ask).await.map_err(trouble)
}

/// Everything up to the end. `good` in the report says whether the helper found
/// everything it needs. Where it ends early the report has what was seen so far.
pub async fn look<U: Usb<Bytes = Vec<u8>>>(usb: &U, helper: &Helper, person: &impl Person) -> (Report, Result<(), Stop>) {
    let mut report = Report::default();
    let result = steps(usb, helper, person, &mut report).await;
    usb.close().await;
    let result = result.map_err(|Stop(why)| Stop(why.lines().map(|l| report.clean(l)).collect::<Vec<_>>().join("\n")));
    if let Err(Stop(why)) = &result {
        report.add("ended early", &why.replace('\n', " "));
    }
    (report, result)
}

async fn steps<U: Usb<Bytes = Vec<u8>>>(usb: &U, helper: &Helper, person: &impl Person, report: &mut Report) -> Result<(), Stop> {
    let seen = only_one(usb, person).await?;
    usb.open(&seen.id, false).await.map_err(|e| trouble(e.into()))?;
    let wire = Wire(usb);
    let Some(serial) = value(&wire, Ask::Serial).await? else { return stop("The phone doesn't say its serial number.") };
    report.secret = serial.clone();
    let product = value(&wire, Ask::Product).await?.unwrap_or_default();
    if product != helper.product {
        return stop(format!("This phone calls itself \"{product}\". This look is only for \"{}\". Nothing was done.", helper.product));
    }
    report.add("phone", &product);
    report.add("helper image", &helper.sha256);

    if value(&wire, Ask::Helper).await?.is_none() {
        if value(&wire, Ask::Userspace).await?.as_deref() == Some("yes") {
            return stop("The phone is in Android's own fastboot. Choose \"Reboot to bootloader\" on it, and start again.");
        }
        start(usb, &wire, helper, person, report).await?;
        came_back(usb, &serial, person, report).await?;
    } else {
        report.add("started", "the helper was running already");
    }

    for (name, ask) in [
        ("battery %", Ask::HelperBattery),
        ("Wi-Fi chip", Ask::HelperWifi),
        ("Android", Ask::HelperAndroid),
        ("Luma on it", Ask::HelperState),
    ] {
        let v = value(&wire, ask).await?;
        report.add(name, v.as_deref().unwrap_or(""));
    }
    match wire.command(Ask::Session).await {
        Ok(_) => {
            let mut said = Vec::new();
            let answer = wire.command_with(Ask::Check, |l| if said.len() < 20 { said.push(l.to_string()) }).await;
            report.good = answer.is_ok();
            let answer = match answer {
                Ok(_) => "everything is there".to_string(),
                Err(WireError::Refused(why)) => format!("no: {why}"),
                Err(e) => return Err(trouble(e)),
            };
            report.add("could install", &answer);
            report.add("it found", &said.join(", "));
            person.say(&format!("\nThe helper says: {}\n", report.clean(&answer)));
        }
        Err(WireError::Refused(_)) => report.add("could install", "not asked, another program has started an installation"),
        Err(e) => return Err(trouble(e)),
    }
    if let Ok(log) = wire.text(Ask::Log).await {
        report.log = log;
    }
    person.pause("Look at the phone now, and take a picture of its screen. Then press Return: the phone restarts into what it had before.");
    match wire.command(Ask::Restart).await {
        Ok(_) | Err(WireError::Left | WireError::Usb(UsbError::Gone)) => person.say("It restarts. See that everything is as before."),
        Err(_) => person.say("It didn't take the restart. Hold Power for 15 seconds; it starts as before."),
    }
    Ok(())
}

async fn start<U: Usb<Bytes = Vec<u8>>>(
    usb: &U,
    wire: &Wire<'_, U>,
    helper: &Helper,
    person: &impl Person,
    report: &mut Report,
) -> Result<(), Stop> {
    match value(wire, Ask::Unlocked).await?.as_deref() {
        Some("yes") => report.add("unlocked", "yes"),
        Some("no") => {
            return stop("This phone is LOCKED, so it starts nothing from outside. Unlocking erases everything on it, and this program doesn't do that. Nothing was done.");
        }
        _ => return stop("The phone doesn't say whether it is unlocked. Nothing was done."),
    }
    for (name, ask) in [
        ("bootloader", Ask::Bootloader),
        ("radio", Ask::Radio),
        ("slot", Ask::Slot),
        ("battery ok", Ask::BatteryOk),
        ("battery voltage", Ask::BatteryVoltage),
        ("largest download", Ask::LargestDownload),
    ] {
        let v = value(wire, ask).await?;
        report.add(name, v.as_deref().unwrap_or(""));
    }
    if usb.phones().await.map_err(|e| trouble(e.into()))?.len() != 1 {
        return stop("Another phone was connected. Leave only one, and start again.");
    }
    person.say("Starting the helper from the phone's memory. Nothing is written.");
    wire.download(&helper.data, helper.data.len() as u64).await.map_err(trouble)?;
    match wire.command(Ask::Boot).await {
        Ok(_) | Err(WireError::Left) => Ok(()),
        Err(e) => Err(trouble(e)),
    }
}

/// Wait for the helper on the same phone.
async fn came_back<U: Usb>(usb: &U, serial: &str, person: &impl Person, report: &mut Report) -> Result<(), Stop> {
    usb.close().await;
    let start = person.now();
    let elapsed = || person.now().saturating_sub(start);
    let mut left = false;
    // The bootloader stays on the bus for a moment. It's busy: leave it alone.
    person.sleep(Duration::from_secs(3));
    while elapsed() < COMES_BACK {
        let all = usb.phones().await.unwrap_or_default();
        match &all[..] {
            [] => left = true,
            [one] => {
                if usb.open(&one.id, false).await.is_ok() {
                    let wire = Wire(usb);
                    if let Ok(Some(_)) = wire.get(Ask::Helper).await {
                        let same = wire.get(Ask::Serial).await.map_err(trouble)?.as_deref() == Some(serial);
                        let on_usb = one.serial.as_deref() == Some(serial);
                        report.add("helper answered", &format!("after {} s", elapsed().as_secs()));
                        report.add("same serial number", if same && on_usb { "yes" } else { "NO" });
                        return if same { Ok(()) } else { stop("Another phone answered. Leave only one connected, and start again.") };
                    }
                    if left && elapsed() > Duration::from_secs(5) && wire.get(Ask::Unlocked).await.is_ok_and(|v| v.is_some()) {
                        return stop("The phone came back to its Fastboot screen: it didn't start the helper. Photograph the screen. A restart brings back what was there.");
                    }
                    usb.close().await;
                }
            }
            _ => return stop("Two phones are connected. Leave only one, and start again."),
        }
        person.sleep(Duration::from_millis(500));
    }
    stop("The helper didn't answer within 90 seconds. Photograph the phone's screen, then hold Power for 15 seconds: the phone starts what it had before.")
}
