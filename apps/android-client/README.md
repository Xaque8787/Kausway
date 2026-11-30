# Kausway Android companion (sideload APK)

One universal APK for Android phones and Android TV/Google TV, API 24+.
It contains ARM64, ARMv7 and x86-64 native libraries and consumes the separately
built Kausway Android AAR. No terminal or embedded media player is needed.

## Install and update

Open the newest appropriate **Client** release on
[GitHub Releases](https://github.com/Xaque8787/Kausway/releases) and download
`kausway-companion-<client-version>-android-universal.apk` and its adjacent
`.sha256` file. Verify the checksum, copy the APK to the device where the browser
or media application will run, and open it to install. Allow installation from
that file manager/browser when Android asks. On TV, transfer it with your preferred
file manager or use `adb install /path/to/companion.apk` from a connected computer.
No app store or store account is needed. Client releases predating the companion
do not contain an APK; CI development downloads remain available below.

Install subsequent published APKs over the existing app (or `adb install -r ...`)
to retain settings, identity and pairing. Published updates use the same application
ID and signing certificate, with an increasing Android version code. Stop the
connection before updating, then reopen the app and reconnect with a blank invitation.
Do not uninstall to perform an ordinary update; uninstalling deletes local pairing.

For development, download `android-companion-development-...` from Build Validation,
extract the Actions ZIP and verify `SHA256SUMS`. Development APKs use a separate
`.debug` application ID and can coexist with the release app. Signing keys may
differ between CI runs; replacing a debug build can require uninstalling it.
The first installation of the release app requires its own pairing; debug state
is not transferred automatically. Unsigned release-candidate APKs are for
publication tooling and cannot be installed directly.

## Connect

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

The service uses Android's `specialUse` foreground-service type for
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
./gradlew :companion:assembleRelease :companion:lintRelease
```

APK: `apps/android-client/build/outputs/apk/debug/companion-debug.apk`.
The release task produces `apps/android-client/build/outputs/apk/release/companion-release-unsigned.apk`.
It reads the Client version from the SDK's synchronized properties and Android
`versionCode` from this app's `release-version.properties`, both sourced from
`releases.toml`. It bundles project/dependency notices and the exact AAR native bytes.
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
Normal CI also verifies the unsigned release APK and performs repeatable signing
with a disposable test key. The manual main-branch Client publisher signs the
verified candidate with the maintainer's persistent key, checks its certificate,
and publishes final checksums/signing provenance without rebuilding the app.
See the [manual publication guide](https://github.com/Xaque8787/Kausway/blob/main/docs/development/publishing.md).
Fresh release installation and an update retaining pairing belong in the manual
acceptance checklist, along with real-device background operation and playback.
