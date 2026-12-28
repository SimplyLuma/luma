<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# biometryd — Architectural Analysis

Source: `src/biometryd/` — project v0.4.1, `libbiometry` SOVERSION 2.0.0. Canonical 2016 original; UBports fork: 2020 Android HAL bridge, 2026 libgbinder AIDL/HIDL rewrite.

## 1. Overall architecture

```
biometryd (daemon_main.cpp → libbiometry shared lib)
└── biometry::Daemon                    CLI multiplexer + device registration
      ├── DeviceRegistrar               fills process-wide device_registry()
      │     ├── builtins: "Dummy", "Plugin", "android" (if WITH_GBINDER)
      │     └── DirectoryEnumerator     ELF-section sniffing of plugin dirs
      └── subcommands: enroll | identify | list-devices | config | test | version | run
            └── run → default Device (JSON config, else getprop ro.product.device oracle → "android")
                  → Runtime (boost::asio, 2 threads + strand)
                  → DispatchingService (devices::Dispatching wraps device)
                  → system bus + dbus::skeleton::Service
```

| Component | Role |
|---|---|
| `daemon.{h,cpp}` | Owns `DeviceRegistrar` + CLI command table; `run()` dispatches args |
| `device_registry.{h,cpp}` | Singleton `unordered_map<Device::Id, Descriptor::Ptr>` |
| `device_registrar.{h,cpp}` | RAII registration of builtin + plugin devices; clears registry on dtor |
| `dispatching_service.{h,cpp}` + `devices/dispatching.{h,cpp}` | Marshals all operation **starts** onto the asio strand; `cancel()` forwarded immediately |
| `runtime.{h,cpp}` | asio io_context, 2 workers, strand, work guard |

Threading: D-Bus + op starts on asio strand; Android HAL callbacks on a separate **GLib main-loop thread** (`GBinderEventLoop`) since libgbinder dispatches via `GMainContext`.

## 2. D-Bus IPC protocol (`src/biometry/dbus/interface.h`, system bus)

| Interface | Path | Members |
|---|---|---|
| `com.ubports.biometryd.Service` | `/` | `DefaultDevice() → o` (`/default_device`) |
| `com.ubports.biometryd.Device` | `/default_device` | `TemplateStore() → o`, `Identifier() → o`, `Verifier() → o` (declared but no handler); `SendFingerDown(u,u,f,f)`, `SendFingerUp()` (UDFPS) |
| `com.ubports.biometryd.TemplateStore` | `/default_device/template_store` | `Size/List/Enroll/Clear(s app, i user) → o`; `Remove(s,i,t id) → o` — each returns a published **Operation object path** |
| `com.ubports.biometryd.Identifier` | `/default_device/identifier` | `IdentifyUser(s app, s reason) → o` |
| `com.ubports.biometryd.Operation` | `.../operation/<kind>/<app>/<uid>/<counter>` | `StartWithOberserver(o)` (typo is literal wire name); `Cancel()` |
| `com.ubports.biometryd.Operation.Observer` | `<op>/observer` (client-exported) | Reverse method calls **from daemon to client**: `OnStarted/OnProgress((d,a{sv}))/OnCancelled(s)/OnFailed(s)/OnSucceeded(v)` — no signals |
| Error | — | `com.ubports.biometryd.Error.NotPermitted` |

- **skeleton/** = server side (installs handlers, forwards to impl); **stub/** = client side (invokes remote methods; used by libbiometry consumers + QML plugin).
- **Auth**: `DaemonCredentialsResolver` pulls `UnixUserID` + AppArmor `LinuxSecurityLabel` from `org.freedesktop.DBus.GetConnectionCredentials`; requests allowed iff `{app,user}` matches credentials, or caller is `unconfined`.
- **Codec** (`dbus/codec.h`): `User→i`, `Application/Reason→s`, `Progress→(d a{sv})`, `Variant→(q v)`, `Void→(v)` dummy struct.
- Policy `data/com.ubports.biometryd.Service.conf`: root owns service; everyone may send; anyone may own Observer names.

## 3. Device plugin model

`biometry::Device` (`include/biometry/device.h`) — plugins implement:

```cpp
virtual TemplateStore& template_store() = 0;   // size/list/enroll/remove/clear → Operation<T>
virtual Identifier&    identifier()     = 0;   // identify_user(app, reason)
virtual Verifier&      verifier()       = 0;   // verify_user(app, user, reason)
virtual void send_finger_down(x, y, minor, major) = 0;  // UDFPS
virtual void send_finger_up() = 0;
```

Plus a `Device::Descriptor` factory (`create(config)`, `name/author/description`). Registration paths:

1. **Builtins**: `Dummy` (no-op test), `Plugin` (loads `.so` from config path), `android` (HAL bridge, `#ifdef WITH_GBINDER`).
2. **Dynamic ELF plugins**: `DirectoryEnumerator` scans `<libdir>/biometryd/plugins` + `/custom/vendor/biometryd/plugins`, reads section `BIOMETRYD_DEVICES_PLUGIN_DESCRIPTOR` via libelf (no dlopen), `MajorVersionVerifier` checks ABI major version; loader resolves `CreateBiometrydDevice`/`DestroyBiometrydDevice`.

Decorators: `Forwarding` (pass-through), `Dispatching` (strand), `FingerprintReader` (guided-enrollment hints: finger present, next direction, scan masks, decoded from progress dict).

**Android device** (`devices/android/`): `android` → operation classes → `android_hal::FingerprintHal` abstraction with two transports — `HidlFingerprintHal` (hwbinder, fingerprint@2.1 + @2.3 UDFPS) and `AidlFingerprintHal` (binder, IFingerprint/ISession session model) — plus `GatekeeperHal` (HIDL@1.0 / AIDL) minting 69-byte `hw_auth_token_t`.

## 4. Enrollment flow

```
D-Bus: DefaultDevice → TemplateStore → Enroll(app,user)
  → credentials verified → androidEnrollOperation published at …/operation/enroll/<app>/<uid>/<n>
  → client: StartWithOberserver(obs_path) → op starts on strand
      on_started() → install Listener → fp_hal->enroll(gid=0, timeout=60, uid)
        HIDL: pre_enroll() → challenge → gatekeeper.auth_token(uid) → enroll(token,gid,timeout)
        AIDL: generateChallenge (await 10 s) → gatekeeper token → session_enroll(HAT parcel) → ICancellationSignal
      capture loop: on_enroll_result(remaining>0) → on_progress(1 − remaining/total)
                    remaining==0 → post_enroll() → on_succeeded(fingerId)
      on_error → on_failed; cancel() → fp_hal->cancel()
```

Gatekeeper token = re-enroll well-known `"default_password"` + verify → 69-byte token. No pre-enroll at the TemplateStore level — it's folded into `FingerprintHal::enroll()`. Template bytes never leave the TEE; only numeric `fingerId` returns.

## 5. Identify / Verify flow

`IdentifyUser(app, reason)` → credential check → `androidIdentificationOperation` → `authenticate(0, 0)` → `on_authenticated`: `fingerId != 0` → `on_succeeded(User(32011))` (hardcoded uid); else `on_failed("FINGER_NOT_RECOGNIZED")`. Verify is the same but returns `verified`/`not_verified`, ignores the target user, and is **not exposed over D-Bus**.

## 6. Template storage

`TemplateStore` ops return `Operation<T>` with results `uint32 / vector<TemplateId> / TemplateId / TemplateId / Void` (`TemplateId = uint64`). No template data crosses the wire by design; templates live in the HAL backing store selected via `set_active_group`. list/size map to HAL `enumerate()`; remove → `remove(gid, fid)`; clear → `remove(0,0)`.

## 7. User / GID management

`User` = `uid_t` wrapper. `Application` = AppArmor label string (`"system"` default, `"unconfined"` trusted). Enrollment passes `user.id` as HAL uid → gatekeeper token. GID always 0, fixed user-0 store path — single-user assumption. Identify returns hardcoded uid 32011.

## 8. Key files

| File | Role |
|---|---|
| `daemon_main.cpp` / `daemon.{h,cpp}` | Entry point; CLI + registrar wiring |
| `device_registry/ device_registrar` | Device registry singleton + population |
| `runtime.{h,cpp}`, `dispatching_service.{h,cpp}` | asio thread pool; strand-dispatching service |
| `cmds/{run,enroll,identify,test,list_devices,config,version}.cpp` | Subcommands |
| `dbus/interface.h`, `dbus/codec.h` | Wire protocol definition + type codecs |
| `dbus/skeleton/*` | Server-side Service/Device/TemplateStore/Identifier/Operation/Observer |
| `dbus/stub/*` | Client-side proxies |
| `include/biometry/{device,template_store,identifier,verifier,operation}.h` | Core device/operation contracts |
| `devices/plugin/{interface.h, enumerator, loader, verifier, device}` | Plugin ABI, ELF sniffing, dlopen loading |
| `devices/{dummy, forwarding, dispatching, fingerprint_reader}` | Builtin devices + decorators |
| `devices/android/{android, fingerprint_hal, hidl_fingerprint_hal, aidl_fingerprint_hal}` | Android device, HAL abstraction |
| `data/com.ubports.biometryd.Service.conf` | D-Bus policy |

## Porting-relevant quirks

1. Identify returns hardcoded `User(32011)`; 2. Verifier not on D-Bus and ignores target user; 3. wire method name typo `StartWithOberserver`; 4. single-user gid-0 assumption; 5. gatekeeper `"default_password"` re-enrolled per token; 6. fake-finger quirk property; 7. last-op-wins HAL listener (no concurrent ops); 8. two threading domains (asio strand vs GLib loop); 9. plugin ABI check = ELF section + major version only.
