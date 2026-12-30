//! The little of a graphics card that a last picture needs: read a picture the screen shows, whatever order the card keeps it in, and draw it with a dissolve.
//! The libraries are opened when they are needed: a machine without them, or without a card, copies plain memory instead.
use std::ffi::{c_char, c_int, c_void, CStr};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
type P = *mut c_void;
fn lib(n: &CStr) -> Option<P> {
    let l = unsafe { libc::dlopen(n.as_ptr(), libc::RTLD_NOW | libc::RTLD_GLOBAL) };
    (!l.is_null()).then_some(l)
}
macro_rules! calls { ($($n:ident: fn($($a:ty),*) $(-> $r:ty)?;)*) => {
    #[allow(non_snake_case)] struct F { $($n: extern "C" fn($($a),*) $(-> $r)?),* }
    impl F { fn open() -> Option<F> { let l = [lib(c"libgbm.so.1")?, lib(c"libEGL.so.1")?, lib(c"libGLESv2.so.2")?];
        let get: extern "C" fn(*const c_char) -> P = unsafe { let p = libc::dlsym(l[1], c"eglGetProcAddress".as_ptr()); if p.is_null() { return None } std::mem::transmute(p) };
        let find = |n: &CStr| -> Option<P> { for l in l { let p = unsafe { libc::dlsym(l, n.as_ptr()) }; if !p.is_null() { return Some(p) } } let p = get(n.as_ptr()); (!p.is_null()).then_some(p) };
        Some(F { $($n: unsafe { std::mem::transmute::<P, extern "C" fn($($a),*) $(-> $r)?>(find(CStr::from_bytes_with_nul(concat!(stringify!($n), "\0").as_bytes()).unwrap())?) }),* }) } }
} }
calls! {
    gbm_create_device: fn(c_int) -> P; gbm_bo_create: fn(P, u32, u32, u32, u32) -> P; gbm_bo_create_with_modifiers2: fn(P, u32, u32, u32, *const u64, u32, u32) -> P; eglQueryDmaBufModifiersEXT: fn(P, c_int, c_int, *mut u64, *mut u32, *mut c_int) -> u32; gbm_bo_get_fd: fn(P) -> c_int; gbm_bo_get_stride: fn(P) -> u32; gbm_bo_get_modifier: fn(P) -> u64; gbm_bo_get_plane_count: fn(P) -> c_int;
    eglGetPlatformDisplayEXT: fn(u32, P, *const c_int) -> P; eglInitialize: fn(P, *mut c_int, *mut c_int) -> u32; eglBindAPI: fn(u32) -> u32; eglCreateContext: fn(P, P, P, *const c_int) -> P; eglMakeCurrent: fn(P, P, P, P) -> u32;
    eglCreateImageKHR: fn(P, P, u32, P, *const c_int) -> P; eglDestroyImageKHR: fn(P, P) -> u32; glEGLImageTargetTexture2DOES: fn(u32, P); glEGLImageTargetRenderbufferStorageOES: fn(u32, P);
    glGenTextures: fn(c_int, *mut u32); glDeleteTextures: fn(c_int, *const u32); glBindTexture: fn(u32, u32); glTexParameteri: fn(u32, u32, c_int); glTexImage2D: fn(u32, c_int, c_int, c_int, c_int, c_int, u32, u32, *const c_void);
    glGenFramebuffers: fn(c_int, *mut u32); glBindFramebuffer: fn(u32, u32); glFramebufferTexture2D: fn(u32, u32, u32, u32, c_int); glFramebufferRenderbuffer: fn(u32, u32, u32, u32); glCheckFramebufferStatus: fn(u32) -> u32; glGenRenderbuffers: fn(c_int, *mut u32); glBindRenderbuffer: fn(u32, u32);
    glCreateShader: fn(u32) -> u32; glShaderSource: fn(u32, c_int, *const *const c_char, *const c_int); glCompileShader: fn(u32); glCreateProgram: fn() -> u32; glAttachShader: fn(u32, u32); glLinkProgram: fn(u32); glGetProgramiv: fn(u32, u32, *mut c_int); glUseProgram: fn(u32);
    glGetUniformLocation: fn(u32, *const c_char) -> c_int; glUniform4f: fn(c_int, f32, f32, f32, f32); glUniform1f: fn(c_int, f32); glGetError: fn() -> u32; glGetString: fn(u32) -> *const c_char;
    glViewport: fn(c_int, c_int, c_int, c_int); glClearColor: fn(f32, f32, f32, f32); glClear: fn(u32); glEnable: fn(u32); glDisable: fn(u32); glBlendFunc: fn(u32, u32); glDrawArrays: fn(u32, c_int, c_int); glReadPixels: fn(c_int, c_int, c_int, c_int, u32, u32, *mut c_void); glFinish: fn(); glPixelStorei: fn(u32, c_int);
}
pub struct Gl {
    f: F,
    d: P,
    gbm: P,
    fb: u32,
    copy: u32,
    fade: u32,
    _dev: OwnedFd,
}
/// A picture as the kernel describes it. `src` is the part that is shown, `at` where on the screen.
pub struct Plane {
    pub format: u32,
    pub w: u32,
    pub h: u32,
    pub modifier: Option<u64>,
    pub fds: Vec<OwnedFd>,
    pub offsets: [u32; 4],
    pub pitches: [u32; 4],
    pub src: [f32; 4],
    pub at: [f32; 4],
}
/// A picture made here for a desktop to show.
pub struct Made {
    pub fd: OwnedFd,
    pub stride: u32,
    pub modifier: u64,
    target: u32,
}
pub const XR24: u32 = 0x34325258;
pub const AR24: u32 = 0x34325241;
const EXT: u32 = 0x8D65;
const T2D: u32 = 0x0DE1;
const FBO: u32 = 0x8D40;
impl Gl {
    pub fn open(dev: OwnedFd) -> Result<Gl, String> {
        let f = F::open().ok_or("no graphics libraries")?;
        let n = std::ptr::null_mut();
        let gbm = (f.gbm_create_device)(dev.as_raw_fd());
        if gbm.is_null() {
            return Err("gbm".into());
        }
        let d = (f.eglGetPlatformDisplayEXT)(0x31D7, gbm, std::ptr::null());
        if d.is_null() || (f.eglInitialize)(d, std::ptr::null_mut(), std::ptr::null_mut()) == 0 {
            return Err("egl".into());
        }
        (f.eglBindAPI)(0x30A0);
        let c = (f.eglCreateContext)(d, n, n, [0x3098, 3, 0x3038].as_ptr());
        if c.is_null() || (f.eglMakeCurrent)(d, n, n, c) == 0 {
            return Err("no context".into());
        }
        let mut g = Gl { f, d, gbm, fb: 0, copy: 0, fade: 0, _dev: dev };
        let mut b = 0;
        (g.f.glGenFramebuffers)(1, &mut b);
        g.fb = b;
        const V: &str = "#version 300 es\nuniform vec4 at; uniform vec4 src; out vec2 p; out vec2 s; void main() { vec2 q = vec2(gl_VertexID & 1, gl_VertexID >> 1); p = q; s = src.xy + q * src.zw; gl_Position = vec4((at.xy + q * at.zw) * 2.0 - 1.0, 0.0, 1.0); }";
        // blue first: so the memory is laid out like the plain pictures of the kernel
        g.copy = g.program(V, "#version 300 es\n#extension GL_OES_EGL_image_external_essl3 : require\nprecision highp float; uniform samplerExternalOES t; in vec2 s; in vec2 p; out vec4 c; void main() { c = texture(t, s).bgra; }")?;
        g.fade = g.program(V, "#version 300 es\nprecision highp float; uniform sampler2D t; uniform float now; in vec2 s; in vec2 p; out vec4 c; void main() { float u = (p.x + p.y) * 0.5; c = vec4(texture(t, s).bgr, 1.0) * (now <= 0.0 ? 1.0 : clamp((u - now * 1.35 + 0.35) / 0.35, 0.0, 1.0)); }")?;
        Ok(g)
    }
    pub fn name(&self) -> String {
        let p = (self.f.glGetString)(0x1F01);
        if p.is_null() {
            "?".into()
        } else {
            unsafe { CStr::from_ptr(p) }.to_string_lossy().into()
        }
    }
    fn program(&self, v: &str, s: &str) -> Result<u32, String> {
        let p = (self.f.glCreateProgram)();
        for (k, t) in [(0x8B31, v), (0x8B30, s)] {
            let h = (self.f.glCreateShader)(k);
            let (a, l) = (t.as_ptr() as *const c_char, t.len() as c_int);
            (self.f.glShaderSource)(h, 1, &a, &l);
            (self.f.glCompileShader)(h);
            (self.f.glAttachShader)(p, h)
        }
        (self.f.glLinkProgram)(p);
        let mut ok = 0;
        (self.f.glGetProgramiv)(p, 0x8B82, &mut ok);
        if ok == 1 {
            Ok(p)
        } else {
            Err("shader".into())
        }
    }
    fn image(
        &self,
        fmt: u32,
        w: u32,
        h: u32,
        modifier: Option<u64>,
        fds: &[OwnedFd],
        off: &[u32; 4],
        pitch: &[u32; 4],
    ) -> Result<P, String> {
        let mut a: Vec<c_int> = vec![0x3057, w as c_int, 0x3056, h as c_int, 0x3271, fmt as c_int, 0x30D2, 1];
        for (k, f) in fds.iter().enumerate() {
            let b = [0x3272, 0x3275, 0x3278, 0x3440][k];
            a.extend([b, f.as_raw_fd(), b + 1, off[k] as c_int, b + 2, pitch[k] as c_int]);
            if let Some(m) = modifier {
                let b = 0x3443 + 2 * k as c_int;
                a.extend([b, m as u32 as c_int, b + 1, (m >> 32) as c_int])
            }
        }
        a.push(0x3038);
        let i = (self.f.eglCreateImageKHR)(self.d, std::ptr::null_mut(), 0x3270, std::ptr::null_mut(), a.as_ptr());
        if i.is_null() {
            Err(format!("the card does not take its own picture back ({:?}, {modifier:x?})", fmt.to_le_bytes().map(|b| b as char)))
        } else {
            Ok(i)
        }
    }
    fn uni(&self, p: u32, n: &CStr, v: [f32; 4]) {
        (self.f.glUniform4f)((self.f.glGetUniformLocation)(p, n.as_ptr()), v[0], v[1], v[2], v[3])
    }
    /// What a screen of w x h shows: its planes from the bottom up, as plain memory (blue, green, red, nothing).
    pub fn read(&self, w: u32, h: u32, planes: &[Plane]) -> Result<Vec<u8>, String> {
        let f = &self.f;
        let mut t = 0;
        (f.glGenTextures)(1, &mut t);
        (f.glBindTexture)(T2D, t);
        (f.glTexImage2D)(T2D, 0, 0x8058, w as c_int, h as c_int, 0, 0x1908, 0x1401, std::ptr::null());
        (f.glBindFramebuffer)(FBO, self.fb);
        (f.glFramebufferTexture2D)(FBO, 0x8CE0, T2D, t, 0);
        if (f.glCheckFramebufferStatus)(FBO) != 0x8CD5 {
            return Err("no target".into());
        }
        (f.glViewport)(0, 0, w as c_int, h as c_int);
        (f.glClearColor)(0., 0., 0., 1.);
        (f.glClear)(0x4000);
        (f.glUseProgram)(self.copy);
        (f.glEnable)(0x0BE2);
        (f.glBlendFunc)(1, 0x0303);
        for p in planes {
            let i = self.image(p.format, p.w, p.h, p.modifier, &p.fds, &p.offsets, &p.pitches)?;
            let mut x = 0;
            (f.glGenTextures)(1, &mut x);
            (f.glBindTexture)(EXT, x);
            for (k, v) in [(0x2801, 0x2601), (0x2800, 0x2601), (0x2802, 0x812F), (0x2803, 0x812F)] {
                (f.glTexParameteri)(EXT, k, v)
            }
            (f.glEGLImageTargetTexture2DOES)(EXT, i);
            let (sw, sh) = (p.w as f32, p.h as f32);
            self.uni(self.copy, c"src", [p.src[0] / sw, p.src[1] / sh, p.src[2] / sw, p.src[3] / sh]);
            self.uni(self.copy, c"at", [p.at[0] / w as f32, p.at[1] / h as f32, p.at[2] / w as f32, p.at[3] / h as f32]);
            (f.glDrawArrays)(5, 0, 4);
            (f.glDeleteTextures)(1, &x);
            (f.eglDestroyImageKHR)(self.d, i);
        }
        let mut v = vec![0u8; (w * h * 4) as usize];
        (f.glPixelStorei)(0x0D05, 4);
        (f.glReadPixels)(0, 0, w as c_int, h as c_int, 0x1908, 0x1401, v.as_mut_ptr() as _);
        (f.glDeleteTextures)(1, &t);
        let e = (f.glGetError)();
        if e != 0 {
            return Err(format!("reading: {e:x}"));
        }
        Ok(v)
    }
    pub fn upload(&self, w: u32, h: u32, b: &[u8]) -> u32 {
        let f = &self.f;
        let mut t = 0;
        (f.glGenTextures)(1, &mut t);
        (f.glBindTexture)(T2D, t);
        for (k, v) in [(0x2801, 0x2600), (0x2800, 0x2600), (0x2802, 0x812F), (0x2803, 0x812F)] {
            (f.glTexParameteri)(T2D, k, v)
        }
        (f.glTexImage2D)(T2D, 0, 0x8058, w as c_int, h as c_int, 0, 0x1908, 0x1401, b.as_ptr() as _);
        t
    }
    /// A picture of our own that a desktop can show without a copy.
    pub fn target(&self, w: u32, h: u32) -> Result<Made, String> {
        self.target_in(w, h, false)
    }
    /// `own`: in one of the orders only this card knows, for the test.
    pub fn target_in(&self, w: u32, h: u32, own: bool) -> Result<Made, String> {
        let mut m = [0u64; 128];
        let mut x = [0u32; 128];
        let mut n = 0;
        if own {
            (self.f.eglQueryDmaBufModifiersEXT)(self.d, AR24 as c_int, 128, m.as_mut_ptr(), x.as_mut_ptr(), &mut n);
        }
        let l: Vec<u64> = (0..n as usize).filter(|k| m[*k] != 0 && x[*k] == 0).map(|k| m[k]).collect();
        let b = if l.is_empty() {
            (self.f.gbm_bo_create)(self.gbm, w, h, AR24, 4)
        } else {
            (self.f.gbm_bo_create_with_modifiers2)(self.gbm, w, h, AR24, l.as_ptr(), l.len() as u32, 4)
        };
        if b.is_null() {
            return Err("no picture".into());
        }
        if (self.f.gbm_bo_get_plane_count)(b) != 1 {
            return Err("a picture in parts".into());
        }
        let fd = (self.f.gbm_bo_get_fd)(b);
        if fd < 0 {
            return Err("no file".into());
        }
        let fd = unsafe { OwnedFd::from_raw_fd(fd) };
        let (stride, modifier) = ((self.f.gbm_bo_get_stride)(b), (self.f.gbm_bo_get_modifier)(b));
        let own = std::slice::from_ref(&fd);
        let i = self.image(AR24, w, h, (modifier != 0x00ff_ffff_ffff_ffff).then_some(modifier), own, &[0; 4], &[stride, 0, 0, 0])?;
        let mut r = 0;
        (self.f.glGenRenderbuffers)(1, &mut r);
        (self.f.glBindRenderbuffer)(0x8D41, r);
        (self.f.glEGLImageTargetRenderbufferStorageOES)(0x8D41, i);
        Ok(Made { fd, stride, modifier, target: r })
    }
    /// The picture `t` with the dissolve as far as `now` (0 whole, 1 gone), finished when this returns: no fence has to travel with it.
    pub fn draw(&self, m: &Made, w: u32, h: u32, t: u32, now: f32) -> bool {
        let f = &self.f;
        (f.glBindFramebuffer)(FBO, self.fb);
        (f.glFramebufferRenderbuffer)(FBO, 0x8CE0, 0x8D41, m.target);
        if (f.glCheckFramebufferStatus)(FBO) != 0x8CD5 {
            return false;
        }
        (f.glViewport)(0, 0, w as c_int, h as c_int);
        (f.glDisable)(0x0BE2);
        (f.glUseProgram)(self.fade);
        (f.glBindTexture)(T2D, t);
        self.uni(self.fade, c"src", [0., 0., 1., 1.]);
        self.uni(self.fade, c"at", [0., 0., 1., 1.]);
        (f.glUniform1f)((f.glGetUniformLocation)(self.fade, c"now".as_ptr()), now);
        (f.glDrawArrays)(5, 0, 4);
        (f.glFinish)();
        (f.glGetError)() == 0
    }
}
