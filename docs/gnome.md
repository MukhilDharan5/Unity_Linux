# GNOME Wayland

Unity uses GNOME's desktop portals and native notification service. Install the Linux update and companion 0.1.19 together, keeping existing application data and pairing.

The main sidebar and content headers use [Adw.ToolbarView](https://gnome.pages.gitlab.gnome.org/libadwaita/doc/main/class.ToolbarView.html) with `ToolbarStyle.FLAT`. Header bars are transparent over their pane's native theme background, removing the horizontal header/content separators in both light and dark appearances. The vertical navigation divider remains native.

## Global menu and top-bar indicator

Unity exports a native GTK4 menu and actions for [Orbit Global Menu](https://github.com/Unmade760/orbit-global-menu). Enable Orbit and install its `global-menu` daemon, then focus Unity to see **File**, **Phone**, **Media**, **Screen**, **View**, **Settings** and **Help** in the panel. The window's menu button provides the same controls. Native Wayland and X11 work without toolkit environment overrides or shortcut mappings.

Enable GNOME's **AppIndicator and KStatusNotifierItem Support** extension (`appindicatorsupport@rgcjonas.gmail.com`) to show Unity's symbolic icon in the top bar. The compact popup keeps **Open Unity**, **Find Phone/Stop Ringing** and **Send Files** at the top, with **Share**, **Phone**, **Media and Audio**, **Screen Sharing**, **Open Page** and **Settings** submenus. Unity publishes this using Gio/D-Bus; no GTK3 AppIndicator library is required.

Both menus expose the same actions:

- Send files or a link, start a new message, browse phone files, open the last received file, or open Photos and Notifications.
- Find or lock the phone, choose Ring/Vibrate/Silent/DND, request hotspot on/off, disconnect an exact phone-reported Bluetooth device, switch the selected phone and refresh connections.
- Choose a phone or laptop player, play/pause/skip, mute either device or adjust its volume by 10%, stream audio in either direction, stop streaming, and choose Automatic/Wi-Fi/Bluetooth audio transport.
- View the phone screen, share the computer for viewing or control, use the phone as an extra or main display, stop sharing, and restore or turn off the laptop display when supported by the active session. Existing capture/remote-input consent still applies.
- Toggle supported phone features and the Firefox companion, choose System/Light/Dark appearance, keep running when the window closes, and show or hide the indicator's phone-status rows.

Enabled and checked states follow the daemon's reports and current permissions. Hotspot, ringer, mute and feature requests do not fake successful state changes. Appearance, audio connection, close-to-tray and status visibility are saved in `~/.config/unity/desktop.json`; the same controls are available in the app's Settings/Media pages.

With **Keep Running When Window Closes** enabled (the default), closing a regular Unity window keeps it available through the indicator while an indicator host is registered. **Quit Unity** or **Ctrl+Q** exits the frontend. The independent daemon continues running. Without a host, the window closes normally; if the host disappears while Unity is hidden, its window reappears. Turning off close-to-tray while hidden also reveals the window. Call-only launches retain their existing lifetime. Launch Unity once after login to get its indicator; installing the client does not enable automatic startup.

Update only the frontend from `Unity_Linux/` with `python3 scripts/install.py --component gtk`, then quit and reopen Unity. Keep the existing daemon and CLI installed; no Android update or pairing reset is needed.

## Clipboard

Install `wl-clipboard` (or `xclip` on X11). The daemon applies incoming text and monitors desktop changes automatically, including while Unity's window is closed. Wayland data-control is used where supported. GNOME automatically falls back to windowless GTK/XWayland clipboard events; keep XWayland and the existing GTK/PyGObject runtime available. A session without either data-control or XWayland cannot provide background reads.

Android applies received text automatically. Background phone-to-computer sending uses Shizuku access while keeping the current keyboard. Without background access, Android permits sending only while Unity has focus. See [automatic clipboard setup and limits](clipboard-sync.md).

## Screen sharing

Install the GNOME portal backend, PipeWire GStreamer source and JPEG/video plugins. Ordinary sharing uses GNOME's display and keyboard/mouse approval chooser. To allow your paired phone to start sharing without a laptop chooser, enable Unity's unattended mode once from the logged-in GNOME Wayland session:

```sh
python3 ~/.local/libexec/unity/setup-screen-sharing.py
```

Choose **View and control computer screen** on the phone for mirroring, or **Use phone as main display** to switch off the laptop panel. Main-display mode creates a temporary virtual monitor, waits for a decoded frame in the visible phone viewer, then makes that monitor primary and disables the physical panel through Mutter DisplayConfig. Extended-display mode keeps the laptop on. No Android update is needed with an existing main-display-capable companion.

The grant is scoped to `org.unityconnect.Unity.Screen` in the `unity-authorized/gnome-screen-sharing` permission-store entry. After that explicit opt-in, Unity uses Mutter's native sessions. Pairing, the active encrypted connection and both screen-feature policies still apply. GNOME's sharing indicator remains visible. Disable unattended mode for future sessions with `python3 ~/.local/libexec/unity/setup-screen-sharing.py --disable`; stop an existing share separately.

The native worker restores the panel before removing the virtual monitor, even when its launcher is killed. The independent five-second heartbeat lease also restores it when delivered frames stop. The daemon retrieves the graphical environment from the user service manager if it started before the desktop session.

On some AMD/KMS laptops, removing eDP from GNOME's logical layout leaves the driver displaying a frozen frame. Unity checks `/sys/class/drm` and uses GNOME's physical power-saving mode when necessary, while the virtual monitor keeps streaming. This fallback is used only when no other physical monitor is active. With other monitors active, an unsupported panel-only shutoff reports an error and restores the layout. The original power mode is journaled and restored with the layout; no brightness setting is changed.

On 2 November 2026, real Fedora 44 / GNOME 50.6 checks decoded live JPEG frames without a chooser, required kernel eDP `disabled` / DPMS `Off`, verified a virtual primary monitor, received further frames and accepted normalized pointer input. Normal shutdown, forced launcher termination and heartbeat expiry restored the original layout and power state and removed the virtual monitor. After the driver power fix, the user confirmed a live desktop on the paired Samsung phone and a fully dark laptop panel. The real daemon reported `streaming`, `phone_primary: true`, `display_on: false`, no display error, and the kernel independently reported eDP `disabled` / DPMS `Off`. Phone touch latency is a separate check. Mutter's native APIs are private and may need updates for future releases: [ScreenCast](https://github.com/GNOME/mutter/blob/main/data/dbus-interfaces/org.gnome.Mutter.ScreenCast.xml), [RemoteDesktop](https://github.com/GNOME/mutter/blob/main/data/dbus-interfaces/org.gnome.Mutter.RemoteDesktop.xml).

## Notifications and Unity Phone

Enable Android notification-listener access and Unity mirroring for ordinary app notifications. New notifications create GNOME alerts; list snapshots remain quiet. Notification clicks forward the GNOME activation token to the verified Unity launcher.

Call windows and call notifications belong exclusively to the separate **Unity Phone** libadwaita application (`unity-phone`). Unity provides its authenticated communication and pairing. Install Unity Phone 1.1.0 and Unity 0.1.43 on Android, choose Unity Phone as the default Android Phone app, allow its permissions and companion access, then enable the bridge from Linux Phone Settings. All available Android call actions and audio endpoints appear in Phone's popup. No oFono setup is required for call state or controls.

Optional computer audio uses the existing Bluetooth hands-free transport. If it needs setup, run `./scripts/setup-bluetooth-calls.sh`, then pair and enable the phone's Calls profile. That setup needs administrator authentication and briefly restarts WirePlumber. Choose audio devices inside Unity Phone, not the main Unity app. GNOME controls foreground focus and stacking.

## Reconnection

Companion 0.1.19 responds to network changes and Bluetooth power-on, cancels pending backoff when a radio returns and keeps at most one connector per radio. Losing a LAN connection leaves Bluetooth intact and vice versa. Interrupted files retain their original connection and require an explicit retry. A rejected feature update is discarded without immediately terminating either authenticated transport; repeated invalid updates still close the offending session.

Automated checks cover isolated TLS/BlueZ links and Android coordinator recovery. Long-term Wi-Fi/Bluetooth stability, OEM power management and real incoming calls remain physical-device checks.

Portal API reference: [Remote Desktop](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html).
