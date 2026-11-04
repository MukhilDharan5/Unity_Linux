# Unity Linux: repository scope

Part of [Unity](https://github.com/MukhilDharan5/Unity). [Core](https://github.com/MukhilDharan5/Unity/blob/main/docs/core.md), [Basic](https://github.com/MukhilDharan5/Unity/blob/main/docs/basic.md) and [Advanced](https://github.com/MukhilDharan5/Unity/blob/main/docs/advanced.md) describe feature boundaries, not additional repositories.

## Ownership

The Rust workspace, daemon, public D-Bus API, CLI, GTK frontend, Linux helpers, packaging and tests live here. The Linux Firefox native host lives here. The browser extension belongs to the separate [Unity Continuity Companion](https://github.com/MukhilDharan5/Unity_Continuity_Companion) repository.

Core starting points are protocol, transport, identity/security and generic session/API code. The existing `unity-core` crate additionally orchestrates features and is not yet a pure communication layer. Everyday companion UI is Basic. PAM, saved unlock, scrcpy, display/input/audio experiments and OEM routines are Advanced.

## Independent development

Build from this repository root using `docs/build.md`. No parent repository is required. Install the daemon/GTK using `python3 scripts/install.py --component all`; install Phone separately with `--component phone`. Phone defaults to adjacent `Unity_Phone/linux`; pass `--phone-source /path/to/Unity_Phone/linux` for another layout. Phone UI integration tests need that checkout; transport/application tests otherwise live here. The Android app is a separate runtime peer, not a required Linux build tree.

The repository split preserves the current implementation and work in progress. It does not create tier-specific packages, enforce privilege isolation, change Android package identities/signers, or establish new physical-device/security validation. Keep protocol and IPC changes coordinated with the other affected repositories.

## Related repositories

| Repository | Purpose |
| --- | --- |
| [Unity](https://github.com/MukhilDharan5/Unity) | Documentation and tier definitions |
| [Unity Linux](https://github.com/MukhilDharan5/Unity_Linux) | Linux communication and platform app |
| [Unity Windows](https://github.com/MukhilDharan5/Unity_Windows) | Windows communication and platform app |
| [Unity Android](https://github.com/MukhilDharan5/Unity_Android) | Android connectivity companion |
| [Unity Phone](https://github.com/MukhilDharan5/Unity_Phone) | Android and Linux Phone apps |
| [Unity Messages](https://github.com/MukhilDharan5/Unity_Messages) | Android and Linux SMS apps |
| [Unity Continuity Companion](https://github.com/MukhilDharan5/Unity_Continuity_Companion) | Firefox extension and browser continuity |
