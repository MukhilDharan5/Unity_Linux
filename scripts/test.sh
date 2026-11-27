#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/env.sh"
cd "$UNITY_ROOT"
cargo fmt --all --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
cargo build --locked --workspace
python3 -m py_compile unity-gtk/unity.py
python3 -m py_compile unity-firefox/firefox-host.py
python3 tests/notification_app_test.py
python3 tests/architecture.py
dbus-run-session -- python3 tests/desktop_launcher.py
python3 tests/pam_integration.py
dbus-run-session -- python3 tests/integration.py
dbus-run-session -- python3 tests/app_bus_integration.py
dbus-run-session -- python3 tests/firefox_integration.py
dbus-run-session -- python3 tests/sound_integration.py
dbus-run-session -- python3 tests/samsung_routines_integration.py
dbus-run-session -- python3 tests/hotspot_prompt_integration.py
dbus-run-session -- python3 tests/media_integration.py
dbus-run-session -- python3 tests/phone_media_integration.py
dbus-run-session -- python3 tests/thumbnail_test.py
dbus-run-session -- python3 tests/telephony_integration.py
dbus-run-session -- python3 tests/hfp_integration.py
dbus-run-session -- python3 tests/bluetooth_integration.py
dbus-run-session -- python3 tests/dual_transport_integration.py
dbus-run-session -- python3 tests/public_wifi_integration.py
dbus-run-session -- python3 tests/connection_recovery_integration.py
dbus-run-session -- python3 tests/receipt_integration.py
dbus-run-session -- python3 tests/clipboard_integration.py
dbus-run-session -- python3 tests/gallery_integration.py
dbus-run-session -- python3 tests/operation_history_integration.py
dbus-run-session -- python3 tests/phone_alerts_integration.py
dbus-run-session -- python3 tests/continuity_integration.py
dbus-run-session -- python3 tests/phone_input_integration.py
dbus-run-session -- python3 tests/phone_camera_integration.py
dbus-run-session -- python3 tests/audio_integration.py
dbus-run-session -- python3 tests/audio_transport_integration.py
dbus-run-session -- python3 tests/screen_integration.py
dbus-run-session -- python3 tests/screen_capture_test.py
dbus-run-session -- python3 tests/gnome_capture_test.py
python3 tests/display_guard_test.py
python3 tests/scrcpy_bridge_test.py
python3 tests/phone_unlock_test.py
dbus-run-session -- python3 tests/scrcpy_integration.py
dbus-run-session -- python3 tests/launcher.py
