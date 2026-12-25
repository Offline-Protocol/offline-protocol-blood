# The Offline Protocol SDK from Blood

Blood bindings for the [Offline Protocol SDK](https://github.com/Offline-Protocol/offline-protocol-sdk):
offline-first messaging over a mesh, with end-to-end encryption. They call the SDK's
[C API](https://github.com/Offline-Protocol/offline-protocol-sdk/blob/main/docs/bridges/c.md), and
every method, record and enum of its interface definition has a typed counterpart here.

> **Experimental.** Blood is pre-alpha, so a new Blood release can break these bindings, and their API
> may change too. Don't use them in production yet.

Made for SDK 0.36.0 and Blood 0.0.23. Tested on macOS arm64. The Linux setup is written but hasn't
been run yet, and Windows isn't set up.

This package has the engine only. It doesn't include Bluetooth, internet relay or Wi-Fi transports, so
your app has to carry the bytes between devices itself.

## Use it

Add the package. It calls C, so it needs `allow_ffi`:

```blood
Package {
    name: "app"
    entry: "app.main"
    caps: [.Stdio]
    deps: [
        Dep {
            name: "offline_protocol"
            source: .Git { url: "https://github.com/Offline-Protocol/offline-protocol-blood.git", tag: "v0.36.0" }
            allow_ffi: true
        }
    ]
    // Where your program finds the native library when it's built.
    ffi: Ffi {
        macos: Link { ld_flags: ["-Lvendor/lib"] }
        linux: Link { ld_flags: ["-Lvendor/lib"] }
    }
}
```

Then get the native library, from a checkout of this repository. It downloads the SDK's release and
checks its SHA-256:

```sh
scripts/fetch-native.sh --to /path/to/app/vendor/lib
```

On macOS a program looks for the library next to itself, then in a `lib` folder next to itself, then
in `/usr/local/lib`. On Linux it looks in `/usr/local/lib` and wherever the system's loader does
(`LD_LIBRARY_PATH`, `ldconfig`).

```blood
namespace app

pub fn main() -> u8 {
    provide { offline_protocol.Native, std.sys.Host } {
        try {
            let engine = offline_protocol.Engine.open(offline_protocol.ProtocolConfig {
                app_label: "com.example.app",
                profile: "default",
                ble_enabled: false,
                wifi_direct_enabled: false,
                internet_enabled: true,
                reticulum_enabled: false,
                nostr_enabled: false,
                prefer_online: false,
                initial_ttl: 8,
                encryption_enabled: true,
                auto_key_exchange: true,
                store_pending: true,
                max_pending_per_peer: 64,
                max_pending_global: 4096,
                pending_ttl_ms: 86_400_000,
                overflow_policy: .DropOldest,
            })?
            defer engine.close()
            std.sys.Stdio.write_out("SDK ${offline_protocol.version()}: ${engine.get_state()?}\n")?
            0
        } catch {
            std.sys.IoError { .. } => 1,
            e => { std.sys.Stdio.eprintln(e.format()); 1 },
        }
    }
}
```

[`examples/quickstart`](examples/quickstart/main.blood) goes on from there: storage, starting, and
two engines exchanging an encrypted message. Run it with `blood run quickstart.main`.

## What to know

- **Names.** Engine methods are methods of `Engine` (`engine.send_message(..)`). Documents are
  `offline_protocol.Data.map_set(engine, ..)`, services are
  `offline_protocol.Services.discover_services(engine)`, and functions that need no engine are bare
  (`offline_protocol.derive_address(key)`).
- **Defaults.** A field with a default in the SDK is an `Option` here. Leave it out and the engine
  uses its own default: these bindings don't keep a copy.
- **Errors.** Every call `fails { offline_protocol.Error }`. `.Refused` is the engine saying no, and
  `e.kind()` says why, as in `.SessionNotReady`. The other cases are mistakes in the call, or a library
  that doesn't match.
- **Your program is the network.** The engine opens no sockets and touches no radio. Take what it wants
  to send (`wifi_direct_get_next_message`, `internet_get_next_message`, ..), send it, report how that
  went, hand it what arrives, and call `process` on a timer.
- **Events** come from `engine.poll_event()`: check `event.kind()`, then read it with
  `event.decode<T>()`. The engine keeps the newest 1000.
- **Storage** goes in before `start`. `initialize_mls_with_file_stores` keeps it in files. Its key
  protects the secrets in them, so keep it in the system's keystore. For storage of your own, see
  `offline_protocol.Storage` and the working one in [`tests/callbacks`](tests/callbacks/callbacks.blood).
- **C callbacks.** Events, transport notifications and storage can also call your own `@c_fn`s. They
  run in the middle of an engine call, so they must never call the engine back.
- **Closing.** `Engine` is linear: a program that could forget to close it doesn't compile.

## Work on it

```sh
scripts/fetch-native.sh     # once: the library, into vendor/lib
blood check && blood test
```

To test a library you built: `scripts/fetch-native.sh --from ../offline-protocol-sdk/target/release/liboffline_protocol_uniffi.dylib`.

`src/generated` and `tests/generated_tests.blood` are written by `tools/generate.py` from
`tools/offline_protocol.udl`, the SDK's interface definition. For a new SDK release:

```sh
python3 tools/generate.py --sdk ../offline-protocol-sdk
```

Then set the version in `SDK_VERSION`, `package.blood` and `tests/engine_tests.blood`, and run
`scripts/fetch-native.sh` and the tests again. The contract tests call every generated function against
the real library, so a method, parameter or result that no longer matches fails by name.
`python3 tools/generate.py --check` fails when the generated files are stale.

## License

The same as the SDK: [AGPL-3.0-only](LICENSE), or a [commercial license](LICENSE-COMMERCIAL.md). It
contains cryptography, see [EXPORT.md](EXPORT.md).
