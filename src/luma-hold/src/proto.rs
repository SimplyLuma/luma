//! Protocol tables read from the XML files.
use std::collections::HashMap;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum K {
    Int,
    Uint,
    Serial,
    Fixed,
    Str,
    Obj,
    New,
    Arr,
    Fd,
}

pub struct Msg {
    pub name: &'static str,
    pub args: Vec<(K, Option<&'static str>, &'static str)>,
    pub since: u32,
    pub destructor: bool,
    /// Objects that must be given, by their place in the arguments.
    pub must: Vec<bool>,
}
pub struct Iface {
    pub name: &'static str,
    pub req: Vec<Msg>,
    pub ev: Vec<Msg>,
}
impl Iface {
    pub fn rop(&self, n: &str) -> u16 {
        self.req.iter().position(|m| m.name == n).unwrap_or_else(|| panic!("{}.{}", self.name, n)) as u16
    }
    pub fn eop(&self, n: &str) -> u16 {
        self.ev.iter().position(|m| m.name == n).unwrap_or_else(|| panic!("{}.{}", self.name, n)) as u16
    }
}

include!(concat!(env!("OUT_DIR"), "/xml.rs"));
fn leak(s: &str) -> &'static str {
    Box::leak(s.to_string().into_boxed_str())
}

pub struct Protos(pub HashMap<&'static str, &'static Iface>);
impl Protos {
    pub fn get(&self, n: &str) -> &'static Iface {
        self.0.get(n).copied().unwrap_or_else(|| panic!("no interface {n}"))
    }
    pub fn load() -> Protos {
        let mut m = HashMap::new();
        for t in XML {
            let opt = roxmltree::ParsingOptions { allow_dtd: true, ..Default::default() };
            let d = roxmltree::Document::parse_with_options(t, opt).unwrap();
            for i in d.root_element().children().filter(|n| n.has_tag_name("interface")) {
                let name = leak(i.attribute("name").unwrap());
                let msgs = |tag: &str| {
                    i.children()
                        .filter(|n| n.has_tag_name(tag))
                        .map(|r| {
                            let mut args = vec![];
                            let mut must = vec![];
                            for a in r.children().filter(|n| n.has_tag_name("arg")) {
                                let an = leak(a.attribute("name").unwrap());
                                let ifc = a.attribute("interface").map(leak);
                                let k = match a.attribute("type").unwrap() {
                                    "int" => K::Int,
                                    "uint" if an == "serial" && name != "zwp_text_input_v3" => K::Serial,
                                    "uint" => K::Uint,
                                    "fixed" => K::Fixed,
                                    "string" => K::Str,
                                    "object" => K::Obj,
                                    "new_id" => K::New,
                                    "array" => K::Arr,
                                    "fd" => K::Fd,
                                    x => panic!("{x}"),
                                };
                                args.push((k, ifc, an));
                                must.push(k == K::Obj && a.attribute("allow-null") != Some("true"));
                            }
                            Msg {
                                name: leak(r.attribute("name").unwrap()),
                                args,
                                must,
                                since: r.attribute("since").and_then(|s| s.parse().ok()).unwrap_or(1),
                                destructor: r.attribute("type") == Some("destructor"),
                            }
                        })
                        .collect::<Vec<_>>()
                };
                m.insert(name, &*Box::leak(Box::new(Iface { name, req: msgs("request"), ev: msgs("event") })));
            }
        }
        Protos(m)
    }
}
