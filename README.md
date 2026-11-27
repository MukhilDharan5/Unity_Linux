# Unity Linux

![Unity Linux overview with a test phone](docs/images/overview.png)

The screenshot shows the current GTK interface with an isolated test device.

Part of [Unity](https://github.com/MukhilDharan5/Unity). This is an independent repository. See [repository scope and dependencies](docs/repository.md) and the [Core / Basic / Advanced definitions](https://github.com/MukhilDharan5/Unity/blob/main/README.md#unity-core-basic-and-advanced). The current sources are combined builds; separate tier builds are not implemented.


The current Android companion source is **Unity 0.1.63**, using the original application name/package. Install **Unity Phone 1.0.1** for its approved signer, set Unity Phone as the default Phone app and enable companion access. The Fedora client consumes complete Phone call state/events via Unity and refreshes visible history/contact searches after provider changes. [Calling setup](docs/telephony.md).

Companion **0.1.55** adds dynamically resizing app windows, **Android desktop** and a separate **Samsung DeX (experimental)** option in Overview and Apps. The phone desktop includes an app launcher, a recent-app dock and floating windows on supported phones. [Desktop mode and resizing](docs/scrcpy.md#scrcpy-desktop-modes).

The **Apps** tab, with companion **0.1.53**, shows a searchable grid of phone launcher apps with their icons. Click an app to open it in a separate phone virtual display streamed by scrcpy. It supports saved-keyring automatic unlock and **Keep phone display off**. Enable **Phone apps**, **Phone screen and control (scrcpy)** and Shizuku on Android; see [phone apps setup](docs/scrcpy.md#phone-apps-in-a-virtual-display).

Companion **0.1.39** fixes scrcpy closing shortly after startup. **Open scrcpy** now runs the saved-credential unlock command first when remote unlock is enabled, then starts sharing. The upstream icon assets are included in Linux installs.

Companion **0.1.38** makes scrcpy the main phone-sharing action in both apps and the Linux menu. [Automatic phone unlock](docs/scrcpy.md#wake-and-unlock) can use a PIN/password saved locally in your desktop keyring. Run `unityctl unlock-setup DEVICE_ID` once, then `unityctl unlock DEVICE_ID`.

Companion Preview **0.1.37** adds [scrcpy phone mirroring and control through
Shizuku](docs/scrcpy.md), without USB/ADB pairing or a capture prompt per session.
Use **Remote Control → Phone screen with scrcpy**, `unityctl mirror DEVICE_ID`
or `unityctl unlock DEVICE_ID` for a wake/keyguard-dismiss attempt.

Use [Bluetooth plus your phone's own hotspot](docs/direct-hotspot.md) without a separate router. Companion **0.1.36** and the Linux update fix hotspot routing, encrypted address discovery and stale LAN sessions after switching networks.

Unity exports matching action menus for Orbit Global Menu and a GNOME AppIndicator: sharing, playback/volume, ringer/hotspot, audio routing, screen modes, feature switches and saved desktop preferences. Closing the window can keep the indicator available; Quit exits the frontend. See [GNOME menus and indicator setup](docs/gnome.md#global-menu-and-top-bar-indicator).

Companion Preview **0.1.35** adds a [Connectivity tab](docs/connectivity.md) with observed phone Mobile Hotspot state, phone-reported connected Bluetooth devices, and Samsung routine switches for Mobile Hotspot and disconnecting an exact device. Enable Phone connectivity and Nearby devices on Android, then configure the matching routine keywords.

An earlier update added original photo/video dragging from the former gallery tiles and exports enabled phone playback to desktop MPRIS/Now Playing, including player controls and high-quality cover art. Install companion Preview **0.1.31** for improved phone artwork selection. See [gallery dragging](docs/gallery.md) and [native media controls](docs/media-sync.md).

The latest Linux update checks the file-opening portal's actual response and falls back to Gio on failure, fixing received-item notification taps. Both main panes use flat libadwaita toolbars: their titlebars inherit each pane's GNOME theme background and have no horizontal divider. Companion Preview **0.1.30** also remembers Wi-Fi trust choices and fixes Android receipt actions.

Companion Preview **0.1.26** adds [phone fingerprint approval for sudo and login](docs/phone-authentication.md), with a native root-owned PAM verifier, hardware-backed phone signing and password fallback. One-time phone credential export and administrator enrollment are required before enabling authentication.

Companion Preview **0.1.25** adds [campus/public Wi-Fi fixes](docs/public-wifi.md): encrypted Bluetooth address refresh, campus address and IPv6 support, a compatible listening port, Wi-Fi routing and network privacy review. All network application data requires pinned TLS 1.3; plaintext discovery is removed.

The Linux project contains the independent Rust `unityd` service, a versioned D-Bus API, `unityctl`, and a GTK4/libadwaita client. Closing or removing the graphical client does not stop the service. The [Android companion](https://github.com/MukhilDharan5/Unity_Android/blob/main/README.md) is a separate project that speaks the same [wire protocol](docs/protocol.md).

```text
unityd/            Tokio user daemon
unity-core/        device lifecycle, sessions, operations, configuration
unity-protocol/    wire messages and capabilities
unity-transport/   framed TLS LAN / Bluetooth RFCOMM and transport selection
unity-security/    identity, pairing credentials, authentication
unity-plugins/     feature modules and transfer handling
unity-ipc/         versioned zbus public API
unityctl/          headless D-Bus client
unity-gtk/         Python/PyGObject GTK4 + libadwaita D-Bus client
unity-screen/      consent-based portal/PipeWire capture helper
unity-firefox/     local Firefox native-messaging bridge to unityd
```

Unity’s Photos view has moved to **Unity Gallery**, a dedicated libadwaita app with viewport-only thumbnails, on-click information and temporary full-resolution viewing. Only Download keeps originals permanently; Copy uses temporary clipboard storage. Install it with `python3 scripts/install.py --component gallery` (source in the sibling `Unity_Gallery/`). Update the daemon and Android companion together. See [gallery behavior and limits](docs/gallery.md).

## Build and install on Fedora

Run these commands from `Unity_Linux/`:

```sh
./scripts/fedora-deps.sh
source scripts/env.sh
python3 scripts/setup-scrcpy.py
./scripts/build.sh
python3 scripts/install.py
systemctl --user daemon-reload
systemctl --user enable --now unityd.service
~/.local/bin/unityctl discover
~/.local/bin/unity-gtk
```

The GTK launcher starts the fixed installed client and approves only that child process using the public D-Bus authorization API. Third-party clients must request and receive their own access grants. Install only the daemon and CLI with `python3 scripts/install.py --component daemon`, or only the GTK client with `--component gtk`. `scripts/uninstall-gtk.py` removes the GTK client while leaving daemon binaries, service, CLI, and trust intact. Installing files does not start or stop services automatically.

The daemon's state needs a Linux filesystem that enforces ownership and permissions. Source on an NTFS mount is fine; install binaries and keep credentials on a normal Linux filesystem. The companion can pair after you compare its phone identity and the computer's full TLS certificate fingerprint. Sensitive Android features require phone-side opt-in and permissions. LAN and Bluetooth Classic RFCOMM stay authenticated together. Bluetooth carries controls and small updates; Wi-Fi / LAN carries files, photos, audio and screen streams. New work falls back to the surviving link while the other reconnects. BLE remains unavailable. Call management and separate HFP computer audio are implemented with companion 0.1.10; see [telephony setup](docs/telephony.md). See [Bluetooth setup and validation](docs/bluetooth.md). Screen sharing and remote locking are implemented in both directions with local permission flows.

## Documentation

- [Automatic connection recovery and TLS certificate changes](docs/connection-recovery.md)
- [Build and dependencies](docs/build.md)
- [Architecture](docs/architecture.md)
- [Public D-Bus API](docs/dbus-api.md)
- [Local Unity app messaging API](docs/app-bus.md)
- [Wire protocol](docs/protocol.md)
- [Security and permissions](docs/security.md)
- [Feature matrix](docs/features.md)
- [Testing and limitations](docs/testing.md)
- [Phone battery power and time estimates](docs/battery-estimates.md)
- [Received file, link and text notifications](docs/received-items.md)
- [Firefox extension connection](docs/firefox-companion.md)

See [Unity](https://github.com/MukhilDharan5/Unity) for the project overview and feature tiers. Linux screenshots remain in `docs/images/`.

[Laptop audio on phone](docs/audio-routing.md) is available from the Media page with companion 0.1.3+, PipeWire-Pulse/PulseAudio and pulseaudio-utils. Update both the daemon and Android app to use it.

[Screen sharing and device locking](docs/screen-and-lock.md) are available in both directions with companion 0.1.4+. Use Remote Control on Linux and Overview/Sharing on Android.

Drop one or more files onto any Unity page or the phone screen viewer to open Files → Send to device with those files selected. Choose the destination using the sidebar device selector, then click Send to device. Selection remains available while disconnected or after a failed transfer. Any file type is accepted with no fixed file-size limit; compress folders before sending. With companion 0.1.5+, received files are saved in the phone’s Downloads/Unity folder after integrity verification.

Phone sound (ringer / DND) is in Media. Phone Mobile Hotspot, connected Bluetooth devices and internet-sharing requests are in Connectivity.

With companion 0.1.9, receiving a file, link or shared text creates a native notification on either device. Tap it to open that exact item; Android text alerts also offer Copy text. Enable phone alerts in Features → Notifications. See [received-item notifications](docs/received-items.md).

[Unity Phone](https://github.com/MukhilDharan5/Unity_Phone/blob/main/linux/README.md) provides the separate libadwaita phone mirror, call windows, contacts and history. Unity transports its state and commands and retains [SMS and Bluetooth audio transport](docs/telephony.md); the main Unity app has no call controls.

Companion 0.1.13 adds [phone control of the shared laptop screen](docs/screen-and-lock.md), an Android keyboard toggle, and a laptop-display-off option in both apps. The panel restores when sharing ends or its connection is lost; KDE unattended startup and panel power-off/restoration were checked on the real desktop; phone gestures and end-to-end latency still need physical-device validation.

The KDE desktop update supports [starting directly from the phone](docs/screen-and-lock.md#starting-entirely-from-the-phone-on-kde) with companion 0.1.13. Enable the dedicated unattended permission once; screen-off now powers down the laptop panel while a temporary mirror keeps phone control working.

[Phone and laptop audio](docs/audio-routing.md) with companion **0.1.22+** adds phone media audio on the laptop and an explicit Automatic / Wi-Fi / Bluetooth selector for both directions. Both control links remain connected. Wi-Fi carries stereo, Bluetooth uses lower-bandwidth mono, and phone capture asks for permission each time.

[Phone as main display](docs/screen-and-lock.md), with companion **0.1.23**, uses a temporary portal virtual monitor and OS output configuration on GNOME/KDE to disable the laptop panel while keeping the phone’s desktop live. Stopping restores the saved layout. The Android viewer supports landscape and portrait with an explicit Rotate control.

Companion **0.1.24** adds [phone as extended display](docs/screen-and-lock.md#phone-as-an-extended-display). It creates a separate monitor beside the laptop, keeps the laptop screen on and preserves the primary monitor. Select the option from either app; phone touch/keyboard control is optional when starting from Linux.

Phone camera and microphone can now be selected by other Linux apps as native input devices. Enable the matching Android features and see [phone input setup](docs/phone-inputs.md).

## Relationship to other Unity projects

The Linux daemon provides the authenticated connection and D-Bus API used by the desktop apps. Pair it with [Unity Android](https://github.com/MukhilDharan5/Unity_Android); [Unity Phone](https://github.com/MukhilDharan5/Unity_Phone) and [Unity Messages](https://github.com/MukhilDharan5/Unity_Messages) provide their own phone and desktop apps. [Unity Gallery](https://github.com/MukhilDharan5/Unity_Gallery) and [Unity WellBeing](https://github.com/MukhilDharan5/Unity_WellBeing) are separate application repositories. [Context Engine](https://github.com/MukhilDharan5/Unity_Context_Engine) reads approved state and [Automation Engine](https://github.com/MukhilDharan5/Unity_Automation_Engine) can issue approved actions. [Continuity Companion](https://github.com/MukhilDharan5/Unity_Continuity_Companion) supplies the Firefox extension; Linux owns its native host.
