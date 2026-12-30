// SPDX-License-Identifier: Apache-2.0
//! The engine for a web page. The page brings the three objects of
//! `page/host.js`; everything large stays in the browser's own memory.

use js_sys::{Function, Promise, Reflect, Uint8Array};
use luma_phone_install::engine::{Engine, Options};
use luma_phone_install::host::{Net, NetError, Person, Seen, Usb, UsbError};
use luma_phone_install::recipe::Allow;
use luma_phone_install::signed::Trust;
use luma_phone_install::words::{Question, Status};
use std::time::Duration;
use wasm_bindgen::prelude::*;
use wasm_bindgen_futures::JsFuture;

#[wasm_bindgen]
extern "C" {
    pub type JsUsb;
    #[wasm_bindgen(method)]
    fn phones(this: &JsUsb) -> Promise;
    #[wasm_bindgen(method)]
    fn open(this: &JsUsb, id: &str, reset: bool) -> Promise;
    #[wasm_bindgen(method)]
    fn close(this: &JsUsb) -> Promise;
    #[wasm_bindgen(method)]
    fn send(this: &JsUsb, data: Uint8Array, ms: f64) -> Promise;
    #[wasm_bindgen(method)]
    fn receive(this: &JsUsb, ms: f64) -> Promise;

    pub type JsNet;
    #[wasm_bindgen(method)]
    fn fetch(this: &JsNet, url: &str, from: f64, length: f64, max: f64) -> Promise;
    #[wasm_bindgen(method)]
    fn sha256(this: &JsNet, data: &Uint8Array) -> Promise;

    pub type JsPerson;
    #[wasm_bindgen(method)]
    fn show(this: &JsPerson, status: &str);
    #[wasm_bindgen(method)]
    fn ask(this: &JsPerson, question: &str) -> Promise;
    #[wasm_bindgen(method, js_name = wantsToStop)]
    fn wants_to_stop(this: &JsPerson) -> bool;
    #[wasm_bindgen(method)]
    fn log(this: &JsPerson, line: &str);

    #[wasm_bindgen(js_namespace = performance, js_name = now)]
    fn performance_now() -> f64;
}

/// `{ kind, message }` of what a page object threw.
fn thrown(e: JsValue) -> (String, String) {
    let get = |k: &str| Reflect::get(&e, &k.into()).ok().and_then(|v| v.as_string()).unwrap_or_default();
    (get("kind"), get("message"))
}

fn usb_error(e: JsValue) -> UsbError {
    let (kind, message) = thrown(e);
    match kind.as_str() {
        "gone" => UsbError::Gone,
        "timeout" => UsbError::Timeout,
        "denied" => UsbError::Denied(message),
        _ => UsbError::Other(message),
    }
}

fn ms(d: Duration) -> f64 {
    d.as_secs_f64() * 1000.0
}

impl Usb for JsUsb {
    type Bytes = Uint8Array;

    async fn phones(&self) -> Result<Vec<Seen>, UsbError> {
        let list = JsFuture::from(self.phones()).await.map_err(usb_error)?;
        let list = js_sys::Array::from(&list);
        Ok(list
            .iter()
            .filter_map(|p| {
                let get = |k: &str| Reflect::get(&p, &k.into()).ok().and_then(|v| v.as_string());
                Some(Seen { id: get("id")?, serial: get("serial") })
            })
            // A test build never talks to a real phone.
            .filter(|p| !cfg!(feature = "testing") || p.serial.as_ref().is_some_and(|s| s.starts_with("PRETEND")))
            .collect())
    }
    async fn open(&self, id: &str, reset: bool) -> Result<(), UsbError> {
        JsFuture::from(self.open(id, reset)).await.map(drop).map_err(usb_error)
    }
    async fn close(&self) {
        let _ = JsFuture::from(self.close()).await;
    }
    async fn send(&self, data: &[u8], limit: Duration) -> Result<(), UsbError> {
        JsFuture::from(self.send(Uint8Array::from(data), ms(limit))).await.map(drop).map_err(usb_error)
    }
    async fn send_bytes(&self, data: &Uint8Array, limit: Duration) -> Result<(), UsbError> {
        JsFuture::from(self.send(data.clone(), ms(limit))).await.map(drop).map_err(usb_error)
    }
    async fn receive(&self, limit: Duration) -> Result<Vec<u8>, UsbError> {
        let a = JsFuture::from(self.receive(ms(limit))).await.map_err(usb_error)?;
        Ok(a.unchecked_into::<Uint8Array>().to_vec())
    }
}

impl Net for JsNet {
    type Bytes = Uint8Array;

    async fn fetch(&self, url: &str, range: Option<(u64, u64)>, max: u64) -> Result<Uint8Array, NetError> {
        let (from, length) = range.map_or((-1.0, 0.0), |(a, n)| (a as f64, n as f64));
        match JsFuture::from(self.fetch(url, from, length, max as f64)).await {
            Ok(b) => Ok(b.unchecked_into()),
            Err(e) => Err(match thrown(e) {
                (k, m) if k == "never" => NetError::Never(m),
                (_, m) => NetError::Later(m),
            }),
        }
    }
    async fn sha256(&self, data: &Uint8Array) -> [u8; 32] {
        let mut d = [0; 32];
        // A digest that can't be made matches nothing.
        if let Ok(b) = JsFuture::from(self.sha256(data)).await
            && let b = b.unchecked_into::<Uint8Array>()
            && b.length() == 32
        {
            b.copy_to(&mut d);
        }
        d
    }
    fn len(&self, data: &Uint8Array) -> u64 {
        data.length() as u64
    }
    fn to_vec(&self, data: &Uint8Array) -> Vec<u8> {
        data.to_vec()
    }
}

impl Person for JsPerson {
    fn show(&self, status: &Status) {
        self.show(&serde_json::to_string(status).expect("json"));
    }
    async fn ask(&self, question: &Question) -> bool {
        let a = JsFuture::from(self.ask(&serde_json::to_string(question).expect("json"))).await;
        a.is_ok_and(|a| a.as_bool() == Some(true))
    }
    fn wants_to_stop(&self) -> bool {
        self.wants_to_stop()
    }
    fn log(&self, line: &str) {
        self.log(line);
    }
    fn now(&self) -> Duration {
        Duration::from_secs_f64(performance_now().max(0.0) / 1000.0)
    }
    async fn sleep(&self, time: Duration) {
        let p = Promise::new(&mut |done, _| {
            let set: Function = Reflect::get(&js_sys::global(), &"setTimeout".into()).expect("setTimeout").unchecked_into();
            let _ = set.call2(&JsValue::NULL, &done, &ms(time).into());
        });
        let _ = JsFuture::from(p).await;
    }
}

/// Installs Luma and gives back the outcome as JSON.
///
/// `options`: `{ catalogue, session, newestCatalogue?, testKey? }`,
/// where the last one only means something in a test build. The result also
/// carries `catalogue_date`, to pass as `newestCatalogue` the next time.
#[wasm_bindgen]
pub async fn install(usb: JsUsb, net: JsNet, person: JsPerson, options: JsValue) -> Result<String, JsValue> {
    let get = |k: &str| Reflect::get(&options, &k.into()).ok().and_then(|v| v.as_string());
    let need = |k: &str| get(k).ok_or_else(|| JsValue::from_str(&format!("options.{k} is missing")));
    #[cfg(feature = "testing")]
    let trust = match get("testKey") {
        Some(k) => Trust::testing(&k).ok_or("options.testKey is not a key")?,
        None => Trust::luma(),
    };
    #[cfg(not(feature = "testing"))]
    let trust = Trust::luma();
    let options = Options {
        trust,
        catalogue: need("catalogue")?,
        newest_catalogue: get("newestCatalogue"),
        session: need("session")?,
        // The page has no switch for unfinished recipes. A test build, which only
        // sees pretend phones, runs them all.
        #[cfg(not(feature = "testing"))]
        allow: Allow::Ready,
        #[cfg(feature = "testing")]
        allow: Allow::Drafts,
    };
    let engine = Engine::new(&usb, &net, &person, options);
    let out = engine.run().await;
    let mut v = serde_json::to_value(&out).expect("json");
    v["catalogue_date"] = serde_json::json!(engine.catalogue_date());
    Ok(v.to_string())
}

/// A phone inside the page, for trying the page without a phone.
#[cfg(feature = "testing")]
#[wasm_bindgen]
pub struct PretendPhone {
    phone: luma_pretend_phone::Phone,
    helpful: luma_pretend_phone::auto::Helpful,
}

#[cfg(feature = "testing")]
#[wasm_bindgen]
impl PretendPhone {
    #[wasm_bindgen(constructor)]
    pub fn new(kind: &str, trouble: &str, storage_mb: usize) -> Result<PretendPhone, JsValue> {
        let mut phone = luma_pretend_phone::auto::phone(kind, storage_mb << 20)?;
        luma_pretend_phone::auto::troubles(&mut phone, trouble)?;
        Ok(PretendPhone { phone, helpful: Default::default() })
    }
    #[wasm_bindgen(js_name = onBus)]
    pub fn on_bus(&mut self) -> bool {
        self.helpful.look(&mut self.phone, performance_now() as u64);
        self.phone.on_bus()
    }
    pub fn serial(&self) -> String {
        self.phone.serial.clone()
    }
    pub fn fresh(&mut self) {
        self.phone.fresh_connection();
    }
    /// False: the phone is gone.
    pub fn send(&mut self, data: &[u8]) -> bool {
        self.phone.send(data).is_ok()
    }
    /// An answer, `undefined` while there is none, `false` when it's gone.
    pub fn receive(&mut self) -> JsValue {
        match self.phone.receive() {
            Ok(Some(a)) => Uint8Array::from(&a[..]).into(),
            Ok(None) => JsValue::UNDEFINED,
            Err(_) => JsValue::FALSE,
        }
    }
    /// What the phone is now, its storage's digest and every command it got.
    pub fn report(&self) -> String {
        serde_json::json!({
            "mode": format!("{:?}", self.phone.mode),
            "installed": self.phone.installed(),
            "commands": self.phone.commands.iter().filter(|c| !c.starts_with("getvar")).collect::<Vec<_>>(),
        })
        .to_string()
    }
}
