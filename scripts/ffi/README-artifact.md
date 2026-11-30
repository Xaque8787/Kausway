# Kausway Python binding development artifact

This is a Linux x86-64/glibc library for testing the client UniFFI interface.
It is not a public Python SDK or an Apple SDK. Python 3.11 or newer is required;
no pip dependencies are needed. Use a Linux installation compatible with the
Ubuntu 24.04 build environment. musl/Alpine, ARM64, Windows and macOS are not
supported by this artifact.

Keep `kausway_client_ffi.py` and `libkausway_client_ffi.so` together. The shared
library is platform-specific; the generated Python source alone is insufficient.
Verify the extracted files from this directory:

```sh
sha256sum --check SHA256SUMS
python3 example.py --data-dir "$HOME/.local/share/kausway-python-test" --pair
```

Enter a new full invitation URL or short code at the hidden prompt. Use the
complete returned proxy URL, including its protected path. Stop with Ctrl+C.
Run again without `--pair` to reconnect using saved identity and pairing.
Use a separate directory from any running CLI client or Android integration.

For deliberately unprotected access by another local application:

```sh
python3 example.py --data-dir "$HOME/.local/share/kausway-python-test" --port 8097 --root-url
```

This intentionally allows other local apps to use the paired host through
`http://127.0.0.1:8097/`. A selected port in use fails; it does not silently change.
Pairing authorizes the device; your application's own login is still required.
No requests, redirects, cookies or manifests are rewritten for the application.

`BUILD-INFO.client-ffi-python.json` identifies the commit, workflow run and file
inventory; `BINDINGS.json` records the client/UniFFI versions and target. This is
a debug-profile validation build, not a release asset. Licenses and dependency
notices are included. UniFFI is MPL-2.0; its upstream source is available at
https://github.com/mozilla/uniffi-rs (use the recorded UniFFI version tag).

See `docs/development/client-bindings.md` in the matching Kausway source checkout
for the API, cancellation contract, lifecycle ownership and Apple SDK boundary.
