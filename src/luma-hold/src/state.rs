//! Everything the hold knows, written down and read again, so that the hold itself can be exchanged while the apps stay open.
//! The new program goes on in the middle of a sentence: apps and desktop keep their connections and notice nothing but a short pause.
//!
//! What is written: one table of all objects (they point at each other, also from app to app), then the apps, then the hold's own things.
//! Files and sockets travel next to it, in the order in which they are counted here.
//! Interfaces go by name and requests by their number inside them, which the protocols never change. A new field needs a new VERSION.
use super::*;
use std::time::Duration;

pub const MAGIC: &[u8; 8] = b"LUMAHOLD";
pub const VERSION: u32 = 1;

pub struct Out {
    b: Vec<u8>,
    pub fds: Vec<Rc<OwnedFd>>,
    ids: HashMap<*const RefCell<Obj>, u32>,
    seen: Vec<ORef>,
}
impl Out {
    pub fn new() -> Out {
        Out { b: vec![], fds: vec![], ids: HashMap::new(), seen: vec![] }
    }
    pub fn n(&mut self, v: u64) {
        self.b.extend(v.to_le_bytes())
    }
    pub fn flag(&mut self, v: bool) {
        self.b.push(v as u8)
    }
    pub fn bytes(&mut self, v: &[u8]) {
        self.n(v.len() as u64);
        self.b.extend(v)
    }
    pub fn list<T>(&mut self, v: impl IntoIterator<Item = T>, mut f: impl FnMut(&mut Out, T)) {
        let v: Vec<T> = v.into_iter().collect();
        self.n(v.len() as u64);
        for x in v {
            f(self, x)
        }
    }
    pub fn fd(&mut self, f: &Rc<OwnedFd>) {
        let k = self.fds.iter().rposition(|x| Rc::ptr_eq(x, f)).unwrap_or_else(|| {
            self.fds.push(f.clone());
            self.fds.len() - 1
        });
        self.n(k as u64)
    }
    fn file(&mut self, f: std::os::fd::BorrowedFd) {
        if let Ok(f) = f.try_clone_to_owned() {
            self.fds.push(Rc::new(f))
        }
        self.n(self.fds.len() as u64 - 1)
    }
    fn age(&mut self, t: Option<Instant>) {
        self.n(t.map(|t| t.elapsed().as_millis() as u64 + 1).unwrap_or(0))
    }
    fn obj(&mut self, o: Option<&ORef>) {
        let Some(o) = o else { return self.n(0) };
        let k = *self.ids.entry(Rc::as_ptr(o)).or_insert_with(|| {
            self.seen.push(o.clone());
            self.seen.len() as u32
        });
        self.n(k as u64)
    }
    fn weak(&mut self, o: &Weak<RefCell<Obj>>) {
        let o = o.upgrade();
        self.obj(o.as_ref())
    }
    fn value(&mut self, r: &R) {
        match r {
            R::I(v) => {
                self.b.push(0);
                self.n(*v as u64)
            }
            R::S(s) => {
                self.b.push(1);
                self.flag(s.is_some());
                self.bytes(s.as_deref().unwrap_or(&[]))
            }
            R::Id(v) => {
                self.b.push(2);
                self.n(*v as u64)
            }
            R::NewGen(s, v, i) => {
                self.b.push(3);
                self.bytes(s);
                self.n(*v as u64);
                self.n(*i as u64)
            }
            R::A(v) => {
                self.b.push(4);
                self.bytes(v)
            }
            R::F(f) => {
                self.b.push(5);
                self.fd(f)
            }
        }
    }
    fn req(&mut self, r: &Req) {
        self.n(r.op as u64);
        self.list(&r.args, |w, a| match a {
            A::V(r) => {
                w.b.push(0);
                w.value(r)
            }
            A::O(o) => {
                w.b.push(1);
                w.obj(o.as_ref())
            }
            A::N => w.b.push(2),
        })
    }
    fn mimes(&mut self, m: &[Vec<u8>]) {
        self.list(m, |w, m| w.bytes(m))
    }
    fn conn(&mut self, c: &Conn) {
        self.file(std::os::fd::AsFd::as_fd(&c.fd));
        self.bytes(&c.inb);
        self.list(&c.infd, |w, f| w.file(std::os::fd::AsFd::as_fd(f)));
        self.list(&c.out, |w, (b, f)| {
            w.bytes(b);
            w.list(f, |w, f| w.fd(f))
        });
        self.flag(c.eof);
    }
    fn object(&mut self, o: &ORef) {
        let o = o.borrow();
        for v in [o.cid, o.sid, o.ver, o.upver, o.cur, o.acks, o.base, o.loose as u32] {
            self.n(v as u64)
        }
        self.bytes(o.iface.name.as_bytes());
        self.n(o.seq);
        for v in [o.dead, o.held, o.tiled] {
            self.flag(v)
        }
        match &o.ctor {
            Ctor::Display => self.b.push(0),
            Ctor::Global(g) => {
                self.b.push(1);
                self.n(*g as u64)
            }
            Ctor::Req(p, r) => {
                self.b.push(2);
                self.obj(Some(p));
                self.req(r)
            }
            Ctor::Server => self.b.push(3),
        }
        self.list(&o.state, |w, r| w.req(r));
        self.obj(o.link.as_ref());
        self.mimes(&o.mimes);
        self.flag(o.offer_of.is_some());
        if let Some((c, s)) = &o.offer_of {
            self.n(*c);
            self.weak(s)
        }
        self.bytes(&o.table);
        self.list(&o.remap, |w, v| w.n(*v as u64));
        self.list(&o.points, |w, (t, p, s)| {
            w.obj(Some(t));
            w.n(*p);
            w.weak(s)
        });
        self.flag(o.surf.is_some());
        let Some(s) = &o.surf else { return };
        self.bytes(s.role.as_bytes());
        self.weak(&s.xdg);
        self.weak(&s.top);
        self.obj(s.attach.as_ref());
        self.flag(s.pend_attach.is_some());
        self.obj(s.pend_attach.as_ref().and_then(|a| a.as_ref()));
        self.list(&s.pending, |w, (o, r)| {
            w.obj(Some(o));
            w.req(r)
        });
        for l in [&s.frames, &s.pend_frames, &s.outputs] {
            self.list(l, |w, o| w.obj(Some(o)))
        }
        self.n(s.commits as u64);
        for v in [s.mapped, s.needs_map, s.refused, s.kb_focus, s.ptr_focus, s.sorted] {
            self.flag(v)
        }
        for v in [s.size.0, s.size.1, s.float_size.0, s.float_size.1] {
            self.n(v as u32 as u64)
        }
        self.age(s.focus_at);
        self.list(&s.stack, |w, o| w.obj(o.as_ref()));
    }
    pub fn client(&mut self, c: &Client) {
        self.n(c.id);
        self.n(c.pid as u32 as u64);
        self.bytes(c.comm.as_bytes());
        self.conn(&c.down);
        self.flag(c.up.is_some());
        if let Some(u) = &c.up {
            self.conn(u)
        }
        for v in [c.ready, c.kb_client_focus, c.key_seen, c.fmt_ready] {
            self.flag(v)
        }
        let sorted = |m: &HashMap<u32, ORef>| {
            let mut v: Vec<(u32, ORef)> = m.iter().map(|(k, o)| (*k, o.clone())).collect();
            v.sort_by_key(|x| x.0);
            v
        };
        for m in [sorted(&c.objs), sorted(&c.bysid)] {
            self.list(m, |w, (k, o)| {
                w.n(k as u64);
                w.obj(Some(&o))
            })
        }
        self.list(&c.live, |w, (k, o)| {
            w.n(*k);
            w.obj(Some(o))
        });
        self.n(c.seq);
        for v in [c.next, c.snext, c.reg_sid, c.probe_sid, c.serial, c.last_up_serial, c.unmapped, c.fmt_sid] {
            self.n(v as u64)
        }
        for l in [&c.free, &c.sfree, &c.pressed] {
            self.list(l, |w, v| w.n(*v as u64))
        }
        self.list(&c.upglob, |w, (n, s, v)| {
            w.n(*n as u64);
            w.bytes(s.as_bytes());
            w.n(*v as u64)
        });
        self.list(&c.ghosts, |w, o| w.obj(Some(o)));
        self.list(c.sord.iter().filter_map(|k| c.smap.get(k).map(|v| (*k, *v))), |w, (k, (e, u, a))| {
            w.n(k as u64);
            w.n(e as u64);
            w.n(u as u64);
            w.flag(a)
        });
        self.n(c.seen_sel[0]);
        self.n(c.seen_sel[1]);
        for t in [c.focus_at, c.t_swap, c.t_mapped, c.dismiss_at] {
            self.age(t)
        }
        self.list(&c.owed, |w, (o, p)| {
            w.obj(Some(o));
            w.n(*p)
        });
        self.list(&c.fmts, |w, (a, b, c)| {
            w.n(*a as u64);
            w.n(*b as u64);
            w.n(*c as u64)
        });
    }
    pub fn selection(&mut self, s: &Selection) {
        self.flag(s.owner.is_some());
        if let Some((c, o)) = &s.owner {
            self.n(*c);
            self.weak(o)
        }
        self.mimes(&s.mimes);
        self.n(s.gen);
    }
    pub fn relay(&mut self, a: &Conn, b: &Conn, comm: &str) {
        self.conn(a);
        self.conn(b);
        self.bytes(comm.as_bytes())
    }
    /// The whole: head, objects (writing one may bring up others), then what was written so far.
    pub fn done(mut self) -> (Vec<u8>, Vec<Rc<OwnedFd>>) {
        let rest = std::mem::take(&mut self.b);
        let mut k = 0;
        while k < self.seen.len() {
            let o = self.seen[k].clone();
            self.object(&o);
            k += 1
        }
        let objects = std::mem::take(&mut self.b);
        let mut b = MAGIC.to_vec();
        b.extend(VERSION.to_le_bytes());
        b.extend((self.seen.len() as u32).to_le_bytes());
        b.extend(objects);
        b.extend(rest);
        (b, self.fds)
    }
}

pub struct In<'a> {
    b: &'a [u8],
    p: usize,
    fds: Vec<Rc<OwnedFd>>,
    all: Vec<ORef>,
}
type Got<T> = Result<T, String>;
impl<'a> In<'a> {
    pub fn new(b: &'a [u8], fds: Vec<Rc<OwnedFd>>, sh: &Shared) -> Got<In<'a>> {
        let mut r = In { b, p: 16, fds, all: vec![] };
        if b.len() < 16 || &b[..8] != MAGIC {
            return Err("not a state of the hold".into());
        }
        let at = |i: usize| u32::from_le_bytes(b[i..i + 4].try_into().unwrap());
        if at(8) != VERSION {
            return Err(format!("written by another version ({})", at(8)));
        }
        if at(12) as usize > b.len() {
            return Err("damaged".into());
        }
        r.all = (0..at(12)).map(|_| new_obj(0, sh.protos.get("wl_display"), 0, 0, Ctor::Server)).collect();
        for k in 0..r.all.len() {
            let o = r.object(sh)?;
            *r.all[k].borrow_mut() = o
        }
        Ok(r)
    }
    fn take(&mut self, n: usize) -> Got<&'a [u8]> {
        let v = self.b.get(self.p..self.p.saturating_add(n)).ok_or("cut off")?;
        self.p += n;
        Ok(v)
    }
    pub fn n(&mut self) -> Got<u64> {
        Ok(u64::from_le_bytes(self.take(8)?.try_into().unwrap()))
    }
    fn w(&mut self) -> Got<u32> {
        Ok(self.n()? as u32)
    }
    fn byte(&mut self) -> Got<u8> {
        Ok(self.take(1)?[0])
    }
    pub fn flag(&mut self) -> Got<bool> {
        Ok(self.byte()? != 0)
    }
    pub fn bytes(&mut self) -> Got<Vec<u8>> {
        let n = self.n()? as usize;
        Ok(self.take(n)?.to_vec())
    }
    pub fn text(&mut self) -> Got<String> {
        Ok(String::from_utf8_lossy(&self.bytes()?).into())
    }
    pub fn list<T>(&mut self, mut f: impl FnMut(&mut Self) -> Got<T>) -> Got<Vec<T>> {
        let n = self.n()? as usize;
        if n > self.b.len() {
            return Err("damaged".into());
        }
        (0..n).map(|_| f(self)).collect()
    }
    pub fn fd(&mut self) -> Got<Rc<OwnedFd>> {
        let k = self.n()? as usize;
        self.fds.get(k).cloned().ok_or("a file is missing".into())
    }
    pub fn file(&mut self) -> Got<OwnedFd> {
        self.fd()?.try_clone().map_err(|e| e.to_string())
    }
    fn age(&mut self) -> Got<Option<Instant>> {
        let a = self.n()?;
        Ok(if a == 0 { None } else { Instant::now().checked_sub(Duration::from_millis(a - 1)).or(Some(Instant::now())) })
    }
    fn obj(&mut self) -> Got<Option<ORef>> {
        let k = self.n()? as usize;
        if k == 0 {
            return Ok(None);
        }
        self.all.get(k - 1).cloned().map(Some).ok_or("an object is missing".into())
    }
    fn some(&mut self) -> Got<ORef> {
        self.obj()?.ok_or("an object is missing".into())
    }
    fn weak(&mut self) -> Got<Weak<RefCell<Obj>>> {
        Ok(self.obj()?.map(|o| Rc::downgrade(&o)).unwrap_or_default())
    }
    fn iface(&mut self, sh: &Shared) -> Got<&'static Iface> {
        let n = self.text()?;
        sh.protos.find(&n).ok_or(format!("unknown interface {n}"))
    }
    fn value(&mut self) -> Got<R> {
        Ok(match self.byte()? {
            0 => R::I(self.w()?),
            1 => {
                let s = self.flag()?;
                let b = self.bytes()?;
                R::S(s.then_some(b))
            }
            2 => R::Id(self.w()?),
            3 => R::NewGen(self.bytes()?, self.w()?, self.w()?),
            4 => R::A(self.bytes()?),
            5 => R::F(self.fd()?),
            k => return Err(format!("damaged: value {k}")),
        })
    }
    fn req(&mut self) -> Got<Req> {
        let op = self.n()? as u16;
        let args = self.list(|r| {
            Ok(match r.byte()? {
                0 => A::V(r.value()?),
                1 => A::O(r.obj()?),
                2 => A::N,
                k => return Err(format!("damaged: argument {k}")),
            })
        })?;
        Ok(Req { op, args })
    }
    fn conn(&mut self) -> Got<Conn> {
        let mut c = Conn::new(self.file()?);
        c.inb = self.bytes()?;
        c.infd = self.list(|r| r.file())?.into();
        c.out = self.list(|r| Ok((r.bytes()?, r.list(|r| r.fd())?)))?.into();
        c.eof = self.flag()?;
        Ok(c)
    }
    fn object(&mut self, sh: &Shared) -> Got<Obj> {
        let mut v = [0u32; 8];
        for x in &mut v {
            *x = self.w()?
        }
        let iface = self.iface(sh)?;
        let seq = self.n()?;
        let (dead, held, tiled) = (self.flag()?, self.flag()?, self.flag()?);
        let ctor = match self.byte()? {
            0 => Ctor::Display,
            1 => {
                let g = self.n()? as usize;
                if g >= sh.globals.len() {
                    return Err("a promise is missing".into());
                }
                Ctor::Global(g)
            }
            2 => Ctor::Req(self.some()?, self.req()?),
            _ => Ctor::Server,
        };
        let state = self.list(|r| r.req())?;
        if state.iter().any(|r| r.op as usize >= iface.req.len()) {
            return Err("unknown request".into());
        }
        let link = self.obj()?;
        let mimes = self.list(|r| r.bytes())?;
        let offer_of = if self.flag()? { Some((self.n()?, self.weak()?)) } else { None };
        let table = self.bytes()?;
        let remap = self.list(|r| Ok(r.n()? as u16))?;
        let points = self.list(|r| Ok((r.some()?, r.n()?, r.weak()?)))?;
        let surf = if self.flag()? {
            let role = self.text()?;
            let role = if role.is_empty() { "" } else { sh.protos.find(&role).ok_or("unknown role")?.name };
            let mut s = Surf { role, xdg: self.weak()?, top: self.weak()?, attach: self.obj()?, ..Default::default() };
            let set = self.flag()?;
            let a = self.obj()?;
            s.pend_attach = set.then_some(a);
            s.pending = self.list(|r| Ok((r.some()?, r.req()?)))?;
            s.frames = self.list(|r| r.some())?;
            s.pend_frames = self.list(|r| r.some())?;
            s.outputs = self.list(|r| r.some())?;
            s.commits = self.w()?;
            (s.mapped, s.needs_map, s.refused, s.kb_focus, s.ptr_focus, s.sorted) =
                (self.flag()?, self.flag()?, self.flag()?, self.flag()?, self.flag()?, self.flag()?);
            s.size = (self.w()? as i32, self.w()? as i32);
            s.float_size = (self.w()? as i32, self.w()? as i32);
            s.focus_at = self.age()?;
            s.stack = self.list(|r| r.obj())?;
            Some(Box::new(s))
        } else {
            None
        };
        let [cid, sid, ver, upver, cur, acks, base, loose] = v;
        Ok(Obj {
            cid,
            sid,
            iface,
            ver,
            upver,
            seq,
            ctor,
            state,
            dead,
            surf,
            link,
            cur,
            held,
            mimes,
            offer_of,
            tiled,
            loose: loose as u8,
            acks,
            table,
            remap,
            base,
            points,
        })
    }
    pub fn client(&mut self, sh: &Shared) -> Got<Client> {
        let (id, pid, name) = (self.n()?, self.w()? as i32, self.text()?);
        let down = self.conn()?;
        let up = if self.flag()? { Some(self.conn()?) } else { None };
        let (ready, kb, key_seen, fmt_ready) = (self.flag()?, self.flag()?, self.flag()?, self.flag()?);
        let objs = self.list(|r| Ok((r.w()?, r.some()?)))?.into_iter().collect();
        let bysid = self.list(|r| Ok((r.w()?, r.some()?)))?.into_iter().collect();
        let live = self.list(|r| Ok((r.n()?, r.some()?)))?.into_iter().collect();
        let seq = self.n()?;
        let mut v = [0u32; 8];
        for x in &mut v {
            *x = self.w()?
        }
        let [next, snext, reg_sid, probe_sid, serial, last_up_serial, unmapped, fmt_sid] = v;
        let (free, sfree, pressed) = (self.list(|r| r.w())?, self.list(|r| r.w())?, self.list(|r| r.w())?);
        let upglob = self.list(|r| Ok((r.w()?, r.text()?, r.w()?)))?;
        let ghosts = self.list(|r| r.some())?;
        let serials = self.list(|r| Ok((r.w()?, (r.w()?, r.w()?, r.flag()?))))?;
        let seen_sel = [self.n()?, self.n()?];
        let (focus_at, t_swap, t_mapped, dismiss_at) = (self.age()?, self.age()?, self.age()?, self.age()?);
        let owed = self.list(|r| Ok((r.some()?, r.n()?)))?;
        let fmts = self.list(|r| Ok((r.w()?, r.w()?, r.w()?)))?;
        Ok(Client {
            id,
            pid,
            rec: sh.record.as_ref().and_then(|d| Rec::new(d, id, &name)),
            comm: name,
            down,
            up,
            old: None,
            ready,
            objs,
            bysid,
            live,
            seq,
            free,
            next,
            sfree,
            snext,
            upglob,
            reg_sid,
            probe_sid,
            ghosts,
            serial,
            smap: serials.iter().copied().collect(),
            sord: serials.iter().map(|s| s.0).collect(),
            last_up_serial,
            seen_sel,
            kb_client_focus: kb,
            buttons: vec![],
            pressed,
            key_seen,
            said_mods: None,
            fence: None,
            fenced: false,
            focus_at,
            t_swap,
            unmapped,
            t_mapped,
            dead: false,
            asked_at: None,
            menus_at: None,
            keeps: false,
            dismiss_at,
            owed,
            fmts,
            fmt_sid,
            fmt_ready,
        })
    }
    pub fn selection(&mut self) -> Got<Selection> {
        let owner = if self.flag()? { Some((self.n()?, self.weak()?)) } else { None };
        Ok(Selection { owner, mimes: self.list(|r| r.bytes())?, gen: self.n()? })
    }
    pub fn relay(&mut self) -> Got<(Conn, Conn, String)> {
        Ok((self.conn()?, self.conn()?, self.text()?))
    }
    pub fn end(&self) -> Got<()> {
        if self.p == self.b.len() {
            Ok(())
        } else {
            Err("more than expected".into())
        }
    }
}
