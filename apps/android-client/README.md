# Kausway companion development APK

One development APK for Android phones and Android TV/Google TV, API 24+.
It contains ARM64, ARMv7 and x86-64 native libraries and consumes the separately
built Kausway Android AAR. No terminal or embedded media player is needed.

Download `android-companion-development-...` from Build Validation, extract the
Actions ZIP, verify `SHA256SUMS` and install the APK on the device where the browser
or media application will run. This is a debug-signed development build. Signing
keys may differ between CI runs; updates can require uninstalling the old debug
build, which removes its local pairing. It is not yet a signed Client release asset.

Create an invitation on your running host. Enter its full URL, or generate a short
code and wait for publication acknowledgment. Choose a free local port (default
8097) and select Connect. To reconnect an already paired client, leave the invitation
blank. The optional relay setting accepts a custom HTTPS relay URL; blank uses
Iroh defaults and `none` disables relays for direct-only tests.

Enter the displayed `http://127.0.0.1:<port>/` address in another application on
this same device, or use Open in browser on a phone. The service intentionally
exposes the paired connection to other local applications. It binds only loopback
and does not make a LAN server or VPN. Other applications must permit HTTP
loopback servers; their redirects, absolute media URLs and playback still need
compatibility testing. Kausway pairing does not replace the media server's login.

The foreground service owns the native client. Leaving the screen, using Home,
rotation or launching another application does not intentionally stop it. Use Stop
in the app or connection notification to shut down while retaining pairing.
Forget pairing removes the saved host; it does not revoke the device on the host.
The invitation is not saved in settings or logged.

This development service uses Android's `specialUse` foreground-service type for
a user-started local gateway, with an explicit subtype description. It is not a
media-playback service and does not use data-sync service timeouts as a substitute
for its lifecycle. It starts from user interaction and does not restart on boot
or after force-stop/process death. If Android terminates it, reopen and reconnect;
pairing survives. Foreground service status cannot guarantee survival under every
device's power management. Notification denial and TV notification presentation
also require real-device acceptance testing.

Touch and D-pad navigation share the same interface. TV launchers use the Leanback
entry; no touchscreen is required. Live status distinguishes listener state from
the SDK's observed connection/authorization/path. The app's local address is not
an address to enter on another device.

## Build and validation

From the repository root, build the AAR first, then the consumer APK:

```sh
bash scripts/android/build-aar.sh
cd sdks/android
./gradlew :companion:assembleDebug :companion:assembleDebugAndroidTest :companion:lintDebug
```

APK: `apps/android-client/build/outputs/apk/debug/companion-debug.apk`.
With the usual native debug host built and an Android emulator booted,
`bash scripts/android/emulator-e2e.sh` runs protected SDK regression tests, root-URL
SDK tests, D-pad focus tests and a companion test that launches a separate test
application/UID to request a Range response while the companion is backgrounded.
It also checks Stop and reconnect with the same identity. The second consumer
activity exists only in the instrumentation APK, not the companion download.

The required workflow runs phone API 35 and Android TV API 36 x86-64 emulators
against the same APK; TV reuses the built AAR/native libraries. Both run the SDK's
1200-byte UDP reachability, pairing and proxy checks before the companion tests.
CI waits for the phone emulator to exit and uses a separate TV emulator port so
the TV boot check cannot mistake the old phone's ADB transport for the TV device.
The companion reports whether initialization, pairing or proxy startup failed;
network metadata is retained under `dist/android-emulator-diagnostics/<mode>/`
in the test-results artifact. Before claiming
device support is fully accepted, test real stock applications, notification
denial, device power management, network transitions and long playback.
Durable release signing, upgrade tests and final Client release publication follow
that acceptance; existing published release inventories remain unchanged here.
