# Phone screen and control with scrcpy

Unity Linux and Android Preview **0.1.39** integrate the unmodified upstream
[scrcpy 5.0.1](https://github.com/Genymobile/scrcpy/releases/tag/v5.0.1) client and
server. scrcpy captures/encodes video, draws the laptop window, handles keyboard,
mouse and touchpad input, and injects phone input. Unity starts the server through
Shizuku and carries scrcpy's sockets over its existing pinned TLS connection.
There is no screen encoder or input-injection implementation in Unity for this mode.
Windows is outside this integration.

## Set up

1. Update Unity Linux's daemon, CLI and GTK client, and install the matching
   `Unity-Preview-0.1.39-debug.apk` over the existing Preview app. Keep app data.
2. Start Shizuku and allow **Unity Preview** in its authorized applications.
3. In Android **Features → Remote control**, enable **Phone screen and control
   (scrcpy)**. Its separate switch starts off. **Allow Shizuku screen control**
   can request the existing Shizuku grant. Restart Shizuku after reboot.
4. In Linux **Remote Control → Screen sharing**, press **Open scrcpy**.
   **Control phone from laptop** enables typing, clicks, drag gestures, wheel
   scrolling and touchpad scrolling in the scrcpy window. Turn it off before
   starting for view-only use. When **Wake and unlock phone** is enabled,
   **Open scrcpy** and the Linux screen menu first run the saved-keyring-credential
   unlock request and wait for its response. Android checks whether authentication
   is needed before typing. There is at most
   one credential attempt. A remaining lock can still be unlocked manually in
   the viewer. Disabling remote unlock preserves ordinary screen sharing.

No USB or wireless ADB pairing is required for this mode. Keep Unity paired and
connected over Wi-Fi/LAN or Bluetooth; Wi-Fi/LAN is preferred for video. Shizuku
must run as shell or root. Device policies may still block capture or injection.
Protected apps and secure lock-screen content may appear black.

“Without a capture prompt” means that the already authorized Shizuku service
starts scrcpy without opening MediaProjection for each session. The Android
sharing notification and **Stop sharing** action remain available. This mode
does not mute the phone, hide capture, or change Android's lock credentials.
Audio is not captured in this integration.

```sh
unityctl list
unityctl mirror DEVICE_ID
unityctl mirror DEVICE_ID --view-only
unityctl run DEVICE_ID scrcpy stop
```

The legacy phone JPEG viewer and all computer-to-phone display modes remain in
**Computer screen and compatibility modes** and continue to use their existing OS approval dialogs.

## Wake and unlock

Enable the separate Android **Features → Wake and unlock phone** switch, then
use Linux's **Unlock** button or:

```sh
unityctl unlock DEVICE_ID
```

Without a saved credential, the command runs Android’s fixed `input keyevent
KEYCODE_WAKEUP` and `wm dismiss-keyguard` commands through Shizuku. A trusted or
non-secure keyguard may dismiss without any interaction. Android’s documented
API [requires credentials for a secure, untrusted keyguard](https://developer.android.com/reference/android/app/KeyguardManager).
The AOSP [`locksettings set-disabled` command](https://android.googlesource.com/platform/frameworks/base/+/master/services/core/java/com/android/server/locksettings/LockSettingsShellCommand.java)
only changes Swipe/None behavior and does not bypass a secure credential.
scrcpy’s screen-off mode controls the panel, not authentication.

For automatic unlock of your own secure phone, configure your existing PIN or
password locally on the laptop. In Unity use **Remote Control → Automatic phone
unlock → Set up**, or run this in your own terminal (the prompt does not echo):

```sh
unityctl unlock-setup DEVICE_ID
unityctl unlock DEVICE_ID
unityctl unlock DEVICE_ID --without-credential
unityctl unlock-forget DEVICE_ID
```

The credential is scoped to that paired phone in the current user’s Secret
Service keyring, accessed through `/usr/bin/secret-tool`. It does not appear in
shell arguments/history, Unity configuration, operation results or logs. The
Unlock button and CLI look it up only when explicitly invoked and send it over
the existing authenticated, pinned TLS control connection. The phone keeps it
only for the attempt and removes it from the command object afterwards.

Android first tries ordinary dismissal. If the device and keyguard remain
locked and a credential was supplied, Shizuku starts a separate, short-lived
control-only instance of the exact upstream scrcpy server. It opens the
keyguard entry UI, clears partial input and submits the credential once. It
checks that the phone is still locked before typing, does not type into an
already unlocked phone, and avoids an extra Enter when the PIN auto-confirms.
The controller process and its temporary jar are removed after the attempt.
Existing mirroring can stay open during this operation.

Only PINs and passwords of 1–128 printable ASCII characters are supported in
this first version; patterns and non-ASCII passwords must be entered manually.
A failed attempt is not retried, and credential attempts are rate-limited to
one per ten seconds. Update the saved credential after changing it on the
phone. `unlocked` requires both keyguard and device lock to be gone;
`credential_required` means authentication still needs attention. Commands
accept no arbitrary shell parameters. This authenticates with your credential;
it does not remove or bypass Android’s lock policy. Unity and Shizuku must
already be running, so it is not a pre-first-unlock boot mechanism.

The main **Share phone screen** action on Android, **View and Control Phone
(scrcpy)** in Linux’s screen menu, and Linux’s main phone-sharing row all use
this integration. Android can initiate the session, and Stop on either app or
the Linux screen menu ends it. The explicitly labeled Android-approval mode
remains available for older computers.

## Build and packaging

From `Unity_Linux` run:

```sh
python3 scripts/setup-scrcpy.py
./scripts/build.sh
python3 scripts/install.py
```

Setup downloads only the official Linux x86_64 release and verifies its pinned
SHA-256 before extracting the client, server, both upstream PNG icons and Apache 2.0 license. Installed
files live in `PREFIX/libexec/unity/scrcpy/` with `scrcpy-bridge.py` alongside.
Android bundles the same upstream server and license in `assets/scrcpy/`;
its SHA-256 is verified before the shell process starts it. The bootstrap
adapter acknowledges scrcpy's ordinary deployment commands because this exact
server is already bundled. It accepts no general ADB or shell requests.

Video and optional control use separate one-use channel tokens, bound to the
paired phone, owning connection generation and transport. The laptop's
temporary forwarding listener binds only to loopback. The phone server listens
only on its random local abstract socket, with no raw scrcpy TCP listener on
the phone's network. Closing a scrcpy window, stopping on either device,
disconnecting its owning link, disabling the feature, revoking Shizuku or
unpairing closes both channels. The Linux helper's stdin lifeline and the
phone's client-death/heartbeat guard stop orphaned processes.

`tests/scrcpy_bridge_test.py` runs the real upstream client and decodes a
synthetic H.264 frame in both control and view-only modes. It also checks parent
exit cleanup. `tests/scrcpy_integration.py` uses real unityd, CLI, D-Bus and TLS
with isolated phone/GUI endpoints to check token replay, invalid channels,
view-only scope, stop, disconnect, feature revocation and unlock result
propagation. Android `ScrcpyTest` checks the bundled hash, version negotiation,
feature/permission gates, Binder caller checks and accurate keyguard results.
These are fixture tests; actual Samsung/Shizuku compatibility needs a phone
running the updated APK.

Physical validation on a Samsung SM-M356B with Shizuku: a remote device-admin lock was followed by credential-free dismissal reporting `credential_required`, then a single saved-keyring-credential attempt reporting `unlocked`. A second explicit lock/unlock cycle also succeeded (about 3.35 seconds for the unlock request). The credential was entered only in the local terminal and was not included in test output.

Preview 0.1.39 corrects an inclusive Android range that requested one extra scrcpy socket after the valid channels were already streaming. The extra socket was rejected, and its eight-second retry timeout closed the entire session. Regression coverage checks exact upstream channel counts in both control and view-only mode, unlock-before-share ordering, duplicate clicks, stale callbacks and phone errors reported after startup.

On-device 0.1.39 validation reproduced the old TLS-close failure after about eleven seconds. With the fix installed, Unity’s laptop app action unlocked a securely locked Samsung phone using the existing saved credential and held a controlled scrcpy session for forty seconds. The app Stop action ended it normally.
