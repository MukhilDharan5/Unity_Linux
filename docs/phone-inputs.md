# Phone camera and microphone as laptop devices

The Android companion and Linux daemon can publish **Unity Phone Camera** as a
V4L2 webcam and **Unity Phone Microphone** as a PulseAudio/PipeWire recording
source. Select them in laptop camera applications, meeting apps, browser device
choosers, or Sound settings. The Unity window can be closed while sharing;
`unityd` and the Android capture service keep the session running.

Camera and microphone have independent feature switches, approval, streams and
Stop actions. They can run together. This is separate from phone media audio,
screen sharing, scrcpy, and Bluetooth call audio. This implementation targets
Linux laptops and Android 10+. It does not install Windows virtual-device drivers.

## Setup

1. Update both the Linux daemon/GTK client and Android companion. Connect their
   authenticated **Wi-Fi / LAN** link; Bluetooth alone cannot carry these streams.
2. On Android, enable **Media → Phone camera / Phone microphone**.
3. For the microphone, run PipeWire with its PulseAudio compatibility server or
   PulseAudio, and install `pulseaudio-utils` (`pactl`, `pacat`).
4. For the camera, install FFmpeg, the `v4l2loopback` kernel module matching the
   running kernel, `v4l2loopback-ctl`, and `v4l-utils`. The module may need signing
   under Secure Boot. Then run once, from the Linux repository:

   ```sh
   sudo python3 scripts/setup-phone-camera.py --apply
   ```

   Installed builds include the helper in `PREFIX/libexec/unity/`. **Media →
   Laptop camera support → Setup** shows the installed command. The helper adds
   a named loopback device alongside existing virtual cameras and enables a
   system service to recreate it after reboot. It does not unload other cameras.
   Linux's normal video-device access permissions apply to the logged-in user.
5. With companion 0.1.52+, open Android **Media → Phone camera and microphone**,
   enable **Allow this computer to start camera** and/or **Allow this computer to
   start microphone**, and grant Android's Camera/Microphone permission once.
   Each grant belongs to the selected pinned computer and sensor separately.
   Start Shizuku and allow Unity so subsequent requests can start while Unity is
   closed. Linux **Media → Phone camera and microphone** can then start either
   device without another phone approval. Without remembered access, sessions
   retain their normal approval notification. Without Shizuku, opening Unity's
   start notification uses the remembered grant without another Share dialog.
6. Select **Unity Phone Camera** or **Unity Phone Microphone** in the target app.
   Both devices remain selectable while Unity's daemon is running, including
   before phone sharing starts and after it stops. The idle camera delivers a
   blank frame and the idle microphone delivers silence. Reopen the app's device
   chooser if it cached an older device list. Start sharing in Unity to send live
   phone capture to the selected device.

Stop from Linux, the phone's sharing notification, or Android Sharing. Disabling
either feature, unpairing, losing its original LAN connection, or stopping the
daemon also closes capture. New sessions use the requesting computer’s remembered grant, or ask for approval if no grant exists. A call
or another camera/recording app can make the sensor unavailable; Android owns
that decision. Sandboxed applications also need their normal camera/microphone
permissions; applications using a camera portal must allow V4L2 virtual cameras.

## Implementation and lifecycle

- `camera` and `microphone` are independently negotiated sensitive capabilities;
  older companions report them unavailable. New IDs are sent to an old desktop
  only after it advertises support, preserving its capability-count limit.
- `Device1.Execute(feature, "start", options)` returns an operation. Camera
  options are `{}` or `{"facing":"front"}` / `{"facing":"back"}`; microphone
  and `stop` use `{}`. Startup remains pending until the first sensor packet
  reaches the native output. Pending operations support cancellation.
- Each `input_hello` carries version 1, device ID, feature and a random one-use
  token delivered through the paired control connection. The daemon binds that
  token to the requesting phone, feature, LAN session generation and permissions.
  Tokens cannot cross sensors, phones, reconnects, or be replayed.
- Microphone packets are big-endian u64 sequence followed by exactly 960 bytes:
  480 frames of 48 kHz mono signed 16-bit little-endian PCM. Repeated, decreasing,
  or negative sequences terminate the stream. `AudioRecord` captures the mic;
  no MediaProjection or notification-listener access is needed.
- Camera packets are big-endian u32 JPEG length then JPEG bytes, limited to
  262144 bytes, 1280 pixels per edge and 921600 pixels. Camera2 normally captures
  640×480, with bounded fallback sizes, sensor/device orientation and a latest
  frame queue at up to 15 fps. FFmpeg writes a fixed 1280×720 YUV420 webcam frame,
  preserving aspect ratio with padding. The helper selects only a named device
  beneath `/sys/devices/virtual/video4linux`, never a physical laptop camera.
- A private hidden null sink feeds an explicitly named remapped recording source.
  The daemon creates it at startup and retains its identity across sharing
  sessions, cancellations, disconnects and daemon crash recovery. It retries
  publishing after an audio-server restart. No
  default-device or stream-move commands are issued. Stop/recovery unload only
  modules with Unity's exact module type and sink/source names, checking the
  short listing because some PipeWire versions omit indices from JSON.
- Camera/microphone use separate Android foreground services and normal Android
  runtime sensor permissions. Remembered requests start from the owner-authenticated Shizuku shell
  service. The two fixed sensor service endpoints require the platform signature
  permission `START_ACTIVITIES_FROM_BACKGROUND`; normal third-party apps cannot
  start them. The receiving service independently checks a live authenticated
  request, runtime permission and one-time or remembered local consent before
  entering capture. Android documents the privileged `START_ACTIVITIES_FROM_BACKGROUND`
  sender exemption for while-in-use foreground services. One-shot requests use
  the visible approval activity. Each capture has a persistent Stop notification
  and is not restarted after process death. Grants are scoped to the original
  authenticated request's computer, never the current UI selection. Unpairing
  removes both grants; revocation cancels pending starts and active remembered
  capture.
- A persistent FFmpeg writer keeps the named loopback camera capture-capable
  for V4L2 and PipeWire discovery even while idle. Starting and stopping phone
  sharing reuse that writer; stopping replaces queued images with blank frames.
  One small blank JPEG per second keeps idle portal clients receiving buffers;
  the driver sustains the nominal frame rate between those updates. The
  daemon retries if the camera helper runs after login or its writer exits.
  If the driver's output-to-capture transition is missing from WirePlumber's
  camera discovery, `pw-cli` exports the same V4L2 device as a native PipeWire
  `Video/Source` for camera portals. It uses the publisher's connection lifetime
  and yields to an existing monitor source to avoid duplicate devices. Install
  PipeWire's `pw-cli` and `pw-dump` tools for this fallback.
- Sensor packets use dedicated pinned TLS sockets. Capture queues are bounded;
  stalled output/network writes and missing input terminate sharing. Audio and
  images are not saved to disk. The loopback camera is configured to show a
  blank timeout frame after input stops. Stopping sharing terminates capture but
  retains silent/blank native devices; daemon shutdown removes its audio modules
  and closes the camera writer. Publishing idle devices never requests phone
  sensor access. Sandboxed apps and websites retain their normal permissions.
  Headless/test environments can set `UNITY_PHONE_CAMERA_DISABLED=1` to skip
  the webcam publisher.

## Validation

`tests/phone_input_integration.py` uses a paired TLS test peer, private D-Bus,
an isolated real PipeWire/Pulse server and WirePlumber. It verifies source
enumeration before sharing, its display name and stable source identity,
microphone PCM reaching `parec`, idle silence, invalid and replayed tokens,
packet replay rejection, cancellation, crash recovery and audio-server restart.
It never captures a real microphone or changes the desktop's audio server.
Its private WirePlumber disables physical ALSA, Bluetooth and camera monitors.
`tests/phone_camera_integration.py` is an opt-in hardware test of the installed
named loopback device (`UNITY_TEST_NATIVE_CAMERA=1`); stop the installed Unity
daemon first so only the test daemon owns its writer. It sends synthetic JPEGs,
checks native and PipeWire readers before/after sharing, and verifies stable
portal source identity. It never captures a physical camera or phone sensor.
Android `PhoneInputTest` covers independent consent/lifecycle, old-peer
capabilities, bounded requests, and Camera2 plane padding/pixel strides. Rust
tests cover command validation and excluding physical video devices.

The named Unity loopback camera was installed on the development laptop on 21 November 2026. Native phone capture and repeated background starts are validated separately from the synthetic transport suite; see the accompanying validation record. Individual meeting applications may still have their own device permissions.

The persistent-device update was installed and verified on 22 November 2026;
see [native input validation](phone-input-native-validation.json) for actual
phone camera/microphone capture, GNOME input enumeration and camera-portal checks.

Upstream references: [v4l2loopback setup and exclusive capabilities](https://github.com/v4l2loopback/v4l2loopback#run),
[PipeWire remapped sources](https://docs.pipewire.org/page_pulse_module_remap_source.html),
[Android foreground service sensor requirements](https://developer.android.com/develop/background-work/services/fgs/service-types).
