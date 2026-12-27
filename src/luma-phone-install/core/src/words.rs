// SPDX-License-Identifier: Apache-2.0
//! Everything a person reads: what is happening, what to do on the phone now,
//! and what went wrong. Each has a stable key, so a page can bring its own
//! layout, pictures or translation.

use crate::family::Target;
use crate::recipe::Plan;
use serde::Serialize;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Step {
    Catalogue,
    Connect,
    CheckPhone,
    AskBattery,
    GetReady,
    AskErase,
    Unlock,
    StartHelper,
    PhoneRestarts,
    CheckAndroid,
    Erase,
    Copy,
    CopyKit,
    Compare,
    WriteStart,
    StartLuma,
    FirstStart,
    PlugBackIn,
    OnePhoneOnly,
    OtherPhone,
    WaitForNetwork,
}

/// What pressing Stop means right now.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum StopMeans {
    /// Nothing was changed.
    NothingChanged,
    /// The phone is unlocked and starts Android as if it were new.
    AndroidAsNew,
    /// Luma is half installed. The next start goes on from there.
    GoOnLater,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub struct Progress {
    pub done: u64,
    pub total: u64,
    /// Only once there is enough to go by.
    pub seconds_left: Option<u64>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Status {
    pub step: Step,
    pub title: String,
    pub now: String,
    /// What to do on the phone, when there is something to do.
    pub on_phone: Option<String>,
    pub progress: Option<Progress>,
    pub stop: StopMeans,
    /// The same as a sentence, for next to the Stop button.
    pub stop_text: &'static str,
}

impl StopMeans {
    pub fn sentence(self) -> &'static str {
        match self {
            StopMeans::NothingChanged => "You can stop now. Nothing on the phone was changed.",
            StopMeans::AndroidAsNew => "You can stop now. The phone is empty and starts Android as if it were new.",
            StopMeans::GoOnLater => "You can stop now and go on later. Until then the phone can't be used.",
        }
    }
}

impl Status {
    pub fn new(step: Step, plan: Option<&Plan>, stop: StopMeans) -> Status {
        let phone = plan.map_or("the phone", |p| p.name.as_str());
        let words = plan.map(|p| &p.recipe.words);
        let fastboot = || match words {
            Some(w) => w.fastboot.clone(),
            None => "Turn the phone off, then open its Fastboot screen. On most phones: hold Volume Down and press Power.".into(),
        };
        // Until Luma can start on its own, a restart ends in Android.
        let reset = || plan.filter(|p| p.family.first_start_reports).map(|_| "If it asks for a factory reset, don't tap it. That would erase Luma.".to_string());
        let (title, now, on_phone): (&str, String, Option<String>) = match step {
            Step::Catalogue => ("Getting ready", "Loading the list of phones and checking its signature.".into(), None),
            Step::Connect => ("Connect your phone", "Waiting for a phone on its Fastboot screen.".into(), Some(fastboot())),
            Step::CheckPhone => ("Checking the phone", format!("Reading what {phone} says about itself. Nothing is changed."), None),
            Step::GetReady => ("Getting ready", "Downloading the parts that start the installation and checking them. Nothing on the phone is changed.".into(), None),
            Step::AskBattery => ("Checking the battery", "Waiting for your answer. Nothing is changed.".into(), None),
            Step::AskErase => ("Ready to install", "Waiting for your answer.".into(), None),
            Step::Unlock => ("Confirm on the phone", "The phone asks whether it may be unlocked. Unlocking erases everything on it.".into(), words.map(|w| w.confirm_unlock.clone())),
            Step::StartHelper => ("Starting the installer on the phone", format!("Sending a small system to {phone}. It does the installing."), None),
            Step::PhoneRestarts => ("The phone restarts", "This can take a minute. Leave the cable in.".into(), None),
            Step::CheckAndroid => ("Checking the phone", "The phone looks for its own firmware and checks its battery. Nothing is changed.".into(), None),
            Step::Erase => ("Making room", match plan.map(|p| p.recipe.target) {
                Some(Target::Sdcard) => "Erasing the memory card in the phone.".into(),
                _ => "Erasing the phone.".into(),
            }, None),
            Step::Copy => ("Installing Luma", "Copying Luma to the phone. You can unplug it by mistake: it goes on where it was.".into(), None),
            Step::CopyKit => ("Installing Luma", format!("Copying what only {phone} needs."), None),
            Step::Compare => ("Checking the result", "The phone reads everything back and compares it.".into(), None),
            Step::WriteStart => ("Almost done", "Writing the part that starts Luma. Leave the cable in.".into(), None),
            Step::StartLuma => ("Starting Luma", "The phone starts Luma. The first start takes a few minutes. Leave the cable in.".into(), reset()),
            Step::FirstStart => ("Luma starts for the first time", "Luma sets the phone up so that it starts on its own. The phone restarts once more by itself. Leave the cable in.".into(), reset()),
            Step::PlugBackIn => ("Plug the phone back in", "The connection is gone. The installation goes on as soon as the phone is back.".into(), Some(format!("If its screen is dark or shows Android: {} {}", fastboot(), reset().unwrap_or_default()).trim().into())),
            Step::OnePhoneOnly => ("Leave only one phone connected", "More than one phone is connected. Unplug the others and the installation goes on.".into(), None),
            Step::OtherPhone => ("That's a different phone", "The installation began with another phone. Unplug this one and connect that one again.".into(), None),
            Step::WaitForNetwork => ("Waiting for the internet", "The download stopped. It goes on by itself as soon as the connection is back.".into(), None),
        };
        Status { step, title: title.into(), now, on_phone, progress: None, stop, stop_text: stop.sentence() }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Question {
    pub key: &'static str,
    pub title: String,
    pub text: String,
    pub yes: String,
    pub no: String,
}

impl Question {
    pub fn battery(plan: &Plan) -> Question {
        let n = plan.battery;
        Question {
            key: "battery",
            title: format!("Is the battery at least {n} % full?"),
            text: format!("{} doesn't tell the computer. Look at its display. If it shows no battery level there, start Android, look there, and open the Fastboot screen again.", plan.name),
            yes: format!("Yes, at least {n} %"),
            no: "No".into(),
        }
    }

    /// `unlisted`: the phone's bootloader is of a later version than the ones
    /// Luma was tried with. Whether that one fits shows only after the unlock.
    pub fn erase(plan: &Plan, locked: bool, unlisted: bool) -> Question {
        let what = match (plan.recipe.target, locked) {
            (Target::Userdata, _) => "This erases everything on the phone: photos, messages, apps and accounts.",
            (Target::Sdcard, true) => "This erases the memory card in the phone. Unlocking also erases the phone itself: photos, messages, apps and accounts.",
            (Target::Sdcard, false) => "This erases the memory card in the phone. Android stays.",
        };
        Question {
            key: "erase",
            title: format!("Install Luma on {}?", plan.name),
            text: format!("{what} It can't be undone.{}{} Keep the phone plugged in until it's finished.{}", if locked {
                // The bootloader's version fits; only Android knows its own.
                builds(plan).map(|b| format!(" Before you go on, check Settings, About phone: the build number must be {b}.")).unwrap_or_default()
            } else {
                String::new()
            }, if locked && unlisted {
                " Luma hasn't been tried with this phone's version yet. If it turns out not to fit, the phone is erased and starts Android as if new."
            } else {
                ""
            }, if plan.family.first_start_reports {
                " If it ever asks for a factory reset, don't tap it. Plug it back in."
            } else {
                ""
            }),
            yes: "Erase and install".into(),
            no: "Cancel".into(),
        }
    }

    pub fn again(plan: &Plan) -> Question {
        Question {
            key: "again",
            title: format!("Luma is already on {}", plan.name),
            text: "Installing it again erases everything on it. Otherwise only the last step is repeated and Luma starts.".into(),
            yes: "Erase and install again".into(),
            no: "Keep it and start Luma".into(),
        }
    }
}

/// What the phone is like after an installation ended early.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum PhoneIs {
    /// Exactly as before.
    Untouched,
    /// Unlocked, which erased it. The maker's Android starts as if new.
    Unlocked,
    /// Partly installed. Starting again goes on or starts over.
    Unfinished,
}

impl PhoneIs {
    pub fn sentence(self) -> &'static str {
        match self {
            PhoneIs::Untouched => "Nothing on the phone was changed.",
            PhoneIs::Unlocked => "The phone is unlocked and empty. Android still starts, as if the phone were new.",
            PhoneIs::Unfinished => "Luma isn't finished on this phone. Start the installation again; it goes on from here.",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case", tag = "problem", content = "detail")]
pub enum Problem {
    Stopped,
    SaidNo,
    CatalogueNotSigned(String),
    CatalogueOld,
    NoNetwork(String),
    FileWrong(String),
    TwoPhones,
    OtherPhone,
    UnknownPhone(String),
    NotYet(String),
    InstallerTooOld(String),
    RecipeUnsafe(String),
    UsbDenied(String),
    AndroidFastboot,
    BatteryLow { needs: u8 },
    BootloaderVersion { has: String },
    AndroidVersion { has: String },
    WrongSlot,
    TooSmall(String),
    CantUnlock,
    UnlockRefused,
    HelperDoesntStart,
    HelperTooNew(String),
    OtherSession,
    HelperSaysNo { code: String, text: String },
    NotSaved(String),
    WriteFailed(String),
    ImageDiffers,
    PhoneSilent,
    PhoneMakesNoSense(String),
    PhoneGone,
    FirstStartFailed(String),
    LumaDoesntReport,
}

impl Problem {
    /// (what happened, what to do)
    pub fn sentences(&self, plan: Option<&Plan>) -> (String, String) {
        let phone = plan.map_or("this phone", |p| p.name.as_str());
        let words = plan.map(|p| &p.recipe.words);
        let again = "Start again.";
        let (what, todo): (String, String) = match self {
            Problem::Stopped => ("You stopped the installation.".into(), String::new()),
            Problem::SaidNo => ("The installation was not started.".into(), String::new()),
            Problem::CatalogueNotSigned(_) => ("The list of phones doesn't carry Luma's signature, so it isn't used.".into(), "Try again later or on another network.".into()),
            Problem::CatalogueOld => ("The list of phones is older than the one this computer already had.".into(), "Try again later.".into()),
            Problem::NoNetwork(_) => ("Luma can't be downloaded right now.".into(), "Check the internet connection, then start again.".into()),
            Problem::FileWrong(_) => ("A downloaded file isn't the one Luma signed, so it isn't used.".into(), "Try again later or on another network.".into()),
            Problem::TwoPhones => ("More than one phone is connected.".into(), "Unplug all but the one you want to install Luma on, then start again.".into()),
            Problem::OtherPhone => ("This is a different phone from the one the installation began with.".into(), "Connect the first phone again, or start again with this one.".into()),
            Problem::UnknownPhone(p) => (format!("Luma can't be installed on this phone ({p})."), "The phones that work are listed on simplyluma.com.".into()),
            Problem::NotYet(name) => (format!("Luma for {name} isn't ready yet."), String::new()),
            Problem::InstallerTooOld(name) => (format!("{name} needs a newer version of this installer."), "Reload the page or update Luma Imager.".into()),
            Problem::RecipeUnsafe(_) => ("The instructions for this phone would write something they must not, so they aren't used.".into(), "This is a mistake on our side. Please report it.".into()),
            Problem::UsbDenied(_) => ("The computer doesn't let the installer use the phone.".into(), "Close other programs that use the phone, plug it in again and allow the connection. On Windows, install Google's USB driver.".into()),
            Problem::AndroidFastboot => ("The phone shows the wrong screen (fastbootd).".into(), words.map_or("Open the phone's Fastboot screen.".into(), |w| w.fastboot.clone())),
            Problem::BatteryLow { needs } => (format!("The battery is too low. It needs at least {needs} %."), "Charge the phone, then start again.".into()),
            Problem::BootloaderVersion { .. } => (format!("The Android on {phone} isn't a version Luma knows, so the installation doesn't start."), update(plan)),
            Problem::AndroidVersion { has } => (format!("The Android on {phone} ({has}) isn't a version Luma knows."), update(plan)),
            Problem::WrongSlot => ("Android on this phone runs from the part Luma would use.".into(), "If Luma is already on this phone, start Android from it first. If an installation was interrupted, restart the phone and start again. Otherwise install one more Android update on the phone, which moves it, and start again.".into()),
            Problem::TooSmall(_) => (format!("{phone} has less room than Luma needs."), "Please report this phone.".into()),
            Problem::CantUnlock => (
                "This phone doesn't allow unlocking.".into(),
                format!("{} If that switch is grey, the phone belongs to a carrier and Luma can't be installed on it.", words.map_or("", |w| w.allow_unlock.as_str())),
            ),
            Problem::UnlockRefused => ("The phone was not unlocked.".into(), "Start again and confirm on the phone within two minutes.".into()),
            Problem::HelperDoesntStart => ("The installer doesn't start on the phone.".into(), "Restart the phone, open its Fastboot screen and start again. Use the cable that came with it, without a hub.".into()),
            Problem::HelperTooNew(_) => ("The installer on the phone and this one don't match.".into(), "Reload the page or update Luma Imager.".into()),
            Problem::OtherSession => ("Another window or computer is installing Luma on this phone.".into(), "Close it. If there is none, restart the phone and start again.".into()),
            Problem::HelperSaysNo { code, text } => match code.as_str() {
                "firmware" => ("The phone's own firmware wasn't found.".into(), "Install the newest Android on the phone, then start again.".into()),
                "space" => (format!("{phone} has less room than Luma needs."), "Please report this phone.".into()),
                "chip" => (format!("This {phone} has a Wi-Fi chip Luma doesn't know yet."), "Please report this phone.".into()),
                "phone" => (format!("The storage of this {phone} isn't laid out as Luma expects."), "Please report this phone.".into()),
                "update" => ("An Android update on the phone isn't finished.".into(), "Start Android once, wait a few minutes until the update is done, then start again.".into()),
                "card" => ("There is no memory card in the phone, or it is too small.".into(), "Put in a memory card of 16 GB or more, then start again.".into()),
                _ => (format!("The phone reports a problem: {}.", text.trim_end_matches('.')), again.into()),
            },
            Problem::NotSaved(_) => ("The phone couldn't put its modem settings in a safe place, so Luma wasn't installed.".into(), "Restart the phone and start again.".into()),
            Problem::WriteFailed(_) => ("The phone can't write to its storage.".into(), format!("{again} If it happens again, the storage may be worn out.")),
            Problem::ImageDiffers => ("What the phone read back isn't what was sent.".into(), format!("{again} The phone copies everything once more.")),
            Problem::PhoneSilent => ("The phone doesn't answer.".into(), "Hold its power button until it restarts, open the Fastboot screen and start again.".into()),
            Problem::PhoneMakesNoSense(_) => ("The phone's answers don't arrive complete.".into(), "Use another cable or another USB port, without a hub, then start again.".into()),
            Problem::FirstStartFailed(why) => (format!("Luma started, but can't start on its own yet: {}.", why.trim_end_matches('.')), "Leave the phone on, plug it in and start again. If it asks for a factory reset, don't tap it.".into()),
            Problem::LumaDoesntReport => ("Luma doesn't start.".into(), "Open the phone's Fastboot screen and start again. If it asks for a factory reset, don't tap it.".into()),
            Problem::PhoneGone => ("The phone didn't come back.".into(), "Plug it in, open its Fastboot screen and start again.".into()),
        };
        (what, todo.trim().to_string())
    }
}

/// `CP41.260814.003.B1`, or several with "or". A draft may not know them.
fn builds(plan: &Plan) -> Option<String> {
    if plan.recipe.needs.no_pairs() {
        return None;
    }
    let build = |android: &str| android.split_once(' ').map_or(android, |(_, b)| b).trim_end_matches('.').to_string();
    let mut all: Vec<String> = plan.recipe.needs.releases.iter().map(|r| build(&r.android)).collect();
    all.extend(plan.recipe.needs.later.as_ref().map(|l| format!("a later one that starts with {}", build(&l.android.starts))));
    Some(all.join(" or "))
}

fn update(plan: Option<&Plan>) -> String {
    let known = plan.and_then(builds).map(|b| format!(" Luma knows build {b}.")).unwrap_or_default();
    format!("Update Android on the phone first, then start again.{known} If the phone already has a newer one, wait for a new version of Luma.")
}

/// How an installation ended.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case", tag = "result")]
pub enum Outcome {
    Installed {
        title: String,
        text: String,
        back_to_android: String,
    },
    Ended {
        #[serde(flatten)]
        problem: Problem,
        what: String,
        todo: String,
        phone_is: PhoneIs,
        phone: &'static str,
        /// The maker's way back, where the phone was changed.
        back_to_android: Option<String>,
    },
}

/// "4 minutes left", for `Progress::seconds_left`.
pub fn time_left(seconds: u64) -> String {
    match seconds {
        0..=59 => "Less than a minute left".into(),
        60..=89 => "About a minute left".into(),
        s => format!("About {} minutes left", (s + 30) / 60),
    }
}
