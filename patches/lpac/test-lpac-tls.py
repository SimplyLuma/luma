#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The curl driver refuses every server the pinned root did not sign.

argv: lpac source tree, built driver_http_curl.so, GSMA root file. Local
servers and throwaway keys only."""
import ctypes, http.server, os, pathlib, ssl, subprocess, sys, tempfile, threading

source, built, root = (pathlib.Path(a).resolve() for a in sys.argv[1:4])
FINGERPRINT = "5E3E91FD454327C3AF5D32A7A73BBC59FE43AA7D85FD32D5DB44423F80A56BB3"


def run(*a):
    return subprocess.run(a, check=True, capture_output=True, text=True).stdout


assert run("openssl", "x509", "-in", str(root), "-noout", "-fingerprint", "-sha256").strip().split("=")[1].replace(":", "") == FINGERPRINT
work = pathlib.Path(tempfile.mkdtemp())


def ca(name):
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "2",
        "-subj", f"/CN={name}", "-keyout", work / f"{name}.key", "-out", work / f"{name}.pem")


def leaf(issuer, name, host):
    (work / "ext").write_text(f"subjectAltName=DNS:{host}\n")
    run("openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", f"/CN={host}",
        "-keyout", work / f"{name}.key", "-out", work / f"{name}.csr")
    run("openssl", "x509", "-req", "-days", "2", "-in", work / f"{name}.csr", "-CA", work / f"{issuer}.pem",
        "-CAkey", work / f"{issuer}.key", "-CAcreateserial", "-extfile", work / "ext", "-out", work / f"{name}.pem")


class Handler(http.server.BaseHTTPRequestHandler):
    hits = []

    def do_POST(self):
        Handler.hits.append(self.server.server_port)
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def serve(name=None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if name:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(work / f"{name}.pem", work / f"{name}.key")
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.handle_error = lambda *a: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_port


ca("pinned"); ca("other")
leaf("pinned", "good", "localhost"); leaf("pinned", "wronghost", "elsewhere.invalid"); leaf("other", "stranger", "localhost")

probe = work / "probe.c"
probe.write_text(r'''
#include <dlfcn.h>
#include <stdio.h>
#include <euicc/interface.h>
#include <driver.h>
int main(int argc,char**argv){
  void*h=dlopen(argv[1],RTLD_NOW);if(!h){puts(dlerror());return 3;}
  struct euicc_driver*d=dlsym(h,"driver_if");if(!d)return 3;
  struct euicc_http_interface i;if(((int(*)(void*))d->init)(&i))return 3;
  uint32_t code=0,n=0;uint8_t*rx=0;const char*headers[]={"Content-Type: application/json",0};
  int r=i.transmit(0,argv[2],&code,&rx,&n,(const uint8_t*)"{}",2,headers);
  printf("%d %u\n",r,code);return 0;}
''')
flags = [f"-I{source}", f"-I{source}/driver", f"-I{source}/euicc", f"-I{source}/include", f"-I{source}/utils", "-I/usr/include/cjson"]
env = dict(os.environ, LD_LIBRARY_PATH=":".join({str(p.parent) for p in built.parents[1].rglob("*.so*")} | {str(built.parent)}))
run("gcc", *flags, probe, "-o", work / "probe", "-ldl")
# The same driver source with a throwaway root, to prove the accepting path.
test_driver = work / "test-driver.so"
subprocess.run(["gcc", "-shared", "-fPIC", *flags, f'-DLPAC_HTTP_CAINFO="{work}/pinned.pem"', source / "driver/http/curl.c",
                "-o", test_driver, "-lcurl", "-lcjson", "-Wl,--unresolved-symbols=ignore-all"], check=True)
utils = [p for p in built.parents[2].rglob("liblpac-utils.so*")]
if utils:
    env["LD_PRELOAD"] = str(utils[0])


def ask(driver, url):
    out = subprocess.run([work / "probe", driver, url], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    return out.stdout.split()


good, wrong, stranger, plain = serve("good"), serve("wronghost"), serve("stranger"), serve()
assert ask(test_driver, f"https://localhost:{good}/") == ["0", "200"], "the pinned root's server must work"
for label, driver, url in (
        ("wrong host name", test_driver, f"https://localhost:{wrong}/"),
        ("another root", test_driver, f"https://localhost:{stranger}/"),
        ("plain http", test_driver, f"http://localhost:{plain}/"),
        ("a server without the GSMA root", built, f"https://localhost:{good}/"),
        ("plain http, shipped driver", built, f"http://localhost:{plain}/")):
    assert ask(driver, url)[0] == "-1", label + " was accepted"
    print("refused:", label)
assert Handler.hits == [good], "a refused server still received a request"
print("ok: only the pinned root is trusted")
