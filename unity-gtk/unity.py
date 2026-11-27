#!/usr/bin/env python3
"""Native Unity client. Phone operations use only the public versioned D-Bus API."""
import base64
import datetime
import json
import math
import os
import re
from pathlib import Path
import shutil
import signal
import stat
import sys
import shlex
import time
import gi

source_helpers = Path(__file__).resolve().parents[1] / 'unity-screen'
if source_helpers.is_dir():
    sys.path.insert(0, str(source_helpers))
from phone_app_launcher import PhoneAppLauncher, replace_file

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, GLibUnix, Gtk, Pango

BUS = 'org.unityconnect'
ROOT = '/org/unityconnect/Manager'


CSS = '''
.unity-content { padding: 24px; }
.unity-card { background: @card_bg_color; border: 1px solid alpha(@window_fg_color, 0.12); border-radius: 16px; }
.notification-card { padding: 18px; }
.metric-card { padding: 16px; }
.media-card { padding: 24px; }
.artwork { border-radius: 12px; background: alpha(@window_fg_color, 0.06); }
.player-control { min-width: 40px; min-height: 40px; }
.player-primary { min-width: 56px; min-height: 56px; border-radius: 50%; }
.unity-sidebar row { margin: 2px 8px; border-radius: 10px; }
.unity-sidebar row:selected { background: alpha(@accent_bg_color, 0.15); }
.unity-sidebar row:selected image, .unity-sidebar row:selected label { color: @accent_color; }
.app-grid flowboxchild { padding: 0; }
.app-tile { padding: 18px 8px 14px; border-radius: 14px; }
'''


def label(text='', style=None, **kwargs):
    widget = Gtk.Label(label=text, xalign=0, **kwargs)
    if kwargs.get('wrap'):
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        widget.set_max_width_chars(80)
    if style:
        widget.add_css_class(style)
    return widget


def inset(widget, value):
    for side in ('start', 'end', 'top', 'bottom'):
        getattr(widget, 'set_margin_' + side)(value)
    return widget


def icon_button(icon, tooltip, callback=None, style=None):
    widget = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
    if style:
        widget.add_css_class(style)
    if callback:
        widget.connect('clicked', callback)
    return widget


def timestamp(value, date=False):
    try:
        dt = datetime.datetime.fromtimestamp(float(value) / 1000)
        return dt.strftime('%d %b · %H:%M' if date else '%H:%M') if value else ''
    except (ValueError, TypeError, OverflowError, OSError):
        return ''


def size_text(value):
    value = max(0, int(value or 0))
    for unit in ('B', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024


def image_texture(image, media=False):
    """Decode only bounded, daemon-validated JPEG data; never fetch remote URLs."""
    if not image or image.get('mime') != 'image/jpeg':
        return None
    if not all(isinstance(image.get(k), int) and 1 <= image[k] <= (1024 if media else 320) for k in ('width', 'height')):
        return None
    try:
        encoded = image['data']
        if len(encoded) > (262144 if media else 43692):
            return None
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > (196608 if media else 32768):
            return None
        texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(raw))
        if (texture.get_width(), texture.get_height()) != (image['width'], image['height']):
            return None
        return texture
    except (ValueError, KeyError, GLib.Error):
        return None

class Client:
    def __init__(self, changed, error):
        self.changed, self.error = changed, error
        self.bus = None
        self.owner_subscription = None
        self.subscription = None
        Gio.bus_get(Gio.BusType.SESSION, None, self._connected)

    def _connected(self, source, result):
        try:
            self.bus = Gio.bus_get_finish(result)
            self.subscription = self.bus.signal_subscribe(BUS, None, None, None, None,
                Gio.DBusSignalFlags.NONE, self._signal)
            self.owner_subscription = self.bus.signal_subscribe('org.freedesktop.DBus',
                'org.freedesktop.DBus', 'NameOwnerChanged', '/org/freedesktop/DBus', BUS,
                Gio.DBusSignalFlags.NONE, self._owner_changed)
            self.changed(ROOT)
        except GLib.Error as e:
            self.error(str(e))

    def _owner_changed(self, bus, sender, path, interface, signal, parameters):
        name, old_owner, new_owner = parameters.unpack()
        if not new_owner:
            self.error('Unity daemon stopped. Start unityd with systemctl --user start unityd.')
        else:
            self.changed("daemon-restarted")

    def _signal(self, bus, sender, path, interface, signal, parameters):
        if interface == 'org.unityconnect.Manager1' and signal == 'Changed':
            self.changed(parameters.unpack()[0])
        elif interface == 'org.unityconnect.Screen1' and signal == 'FrameAvailable':
            self.changed('screen-frame:' + path)
        elif interface == 'org.freedesktop.DBus.Properties':
            self.changed(path)

    def call(self, path, interface, method, signature='()', args=(), done=None, failed=None):
        if self.bus is None:
            (failed or self.error)('Session bus is unavailable.')
            return
        def finished(source, result):
            try:
                value = source.call_finish(result).unpack()
                if done:
                    done(value[0] if len(value) == 1 else value)
            except GLib.Error as e:
                (failed or self.error)(e.message)
        self.bus.call(BUS, path, interface, method, GLib.Variant(signature, args), None,
                      Gio.DBusCallFlags.NONE, 55000 if method == 'ControlPeripherals' else 10000, None, finished)

    def manager(self, method, signature='()', args=(), done=None):
        self.call(ROOT, 'org.unityconnect.Manager1', method, signature, args, done)


def call_duration(seconds):
    seconds = max(0, int(seconds))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}:{minutes:02d}:{seconds:02d}' if hours else f'{minutes:02d}:{seconds:02d}'

class Window(Adw.ApplicationWindow):
    def __init__(self, app, client_factory=Client):
        super().__init__(application=app, title='Unity', default_width=1140, default_height=780)
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.devices, self.path, self.capabilities = {}, None, {}
        self.firefox_updating = False
        self.firefox_signature = None
        self.firefox_status = {}
        self.notification_code_copy = None
        self.code_copy_pending = False
        self.code_copy_revision = 0
        self.pending_refresh = self.authorized = self.requested_access = False
        self.access_check_pending = False
        self.bus_name = None
        self.pairing_active = self.updating_dropdown = False
        self.operations = {}
        self.pending_files = []
        self.file_sending = False
        self.file_send_token = 0
        self.file_send_error = ''
        self.file_send_notice = ''
        self.generation = 0
        self.properties_revision = self.state_request_revision = 0
        self.last_notifications = None
        self.notification_cards = {}
        self.pending_seek = None
        self.popup_only = False
        self.popup_device = None
        self.open_page = None
        self.cap_signature = None
        self.phone_connectivity_state = {}
        self.connectivity_updating = False
        self.hotspot_command_pending = False
        self.bluetooth_commands_pending = set()
        self.phone_device_rows = {}
        self.connectivity_notice = ''
        self.laptop_peripherals = None
        self.phone_peripherals = {}
        self.peripheral_signatures = {}
        self.peripheral_poll = None
        self.laptop_scan_pending = self.laptop_peripheral_pending = False
        self.laptop_peripheral_revision = 0
        self.phone_peripheral_pending = None
        self.laptop_bluetooth_allowed = self.bluetooth_permission_updating = False
        self.laptop_scan_error = ''
        self.desktop_preferences_updating = False
        self.ringer_state = {}
        self.app_items, self.app_rows = [], []
        self.app_context_menu = None
        self.app_icon_queue, self.app_icon_cache = [], {}
        self.app_icon_inflight = 0
        self.app_icon_revision = 0
        self.apps_loaded = self.apps_request = None
        self.apps_notice = ''
        self.desktop_modes = {}
        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.split = Adw.NavigationSplitView(min_sidebar_width=220, max_sidebar_width=260,
                                             sidebar_width_unit=Adw.LengthUnit.SP)
        self.toasts.set_child(self.split)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.sidebar_toolbar = Adw.ToolbarView(top_bar_style=Adw.ToolbarStyle.FLAT)
        self.sidebar_header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title='Unity'))
        self.app_menu = Gtk.MenuButton(icon_name='open-menu-symbolic', tooltip_text='Unity menu')
        self.app_menu.set_popover(Gtk.PopoverMenu.new_from_model_full(app.get_menubar(), Gtk.PopoverMenuFlags.NESTED))
        self.sidebar_header.pack_end(self.app_menu)
        self.sidebar_toolbar.add_top_bar(self.sidebar_header)
        self.sidebar_toolbar.set_content(sidebar)
        self.device_dropdown = Gtk.DropDown(model=Gtk.StringList.new(['No paired devices']))
        inset(self.device_dropdown, 12)
        self.device_dropdown.connect('notify::selected', self.device_selected)
        sidebar.append(self.device_dropdown)
        self.nav = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.nav.add_css_class('navigation-sidebar')
        self.nav.add_css_class('unity-sidebar')
        self.nav.connect('row-selected', self.navigate)
        nav_scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        nav_scroll.set_child(self.nav)
        sidebar.append(nav_scroll)
        footer = inset(label('Local. Private. Connected.', 'dim-label'), 18)
        footer.add_css_class('caption')
        sidebar.append(footer)
        self.split.set_sidebar(Adw.NavigationPage.new(self.sidebar_toolbar, 'Unity'))
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.title = Adw.WindowTitle(title='Overview', subtitle='')
        self.content_toolbar = Adw.ToolbarView(top_bar_style=Adw.ToolbarStyle.FLAT)
        self.content_header = Adw.HeaderBar(title_widget=self.title)
        self.content_toolbar.add_top_bar(self.content_header)
        self.content_toolbar.set_content(content)
        self.banner = Adw.Banner(title='Connecting to Unity…', revealed=True)
        self.banner.set_button_label('Retry')
        self.banner.connect('button-clicked', self.banner_action)
        content.append(self.banner)
        self.stack = Gtk.Stack(vexpand=True)
        content.append(self.stack)
        self.split.set_content(Adw.NavigationPage.new(self.content_toolbar, 'Overview'))
        self.pages = {}
        self.build_pages()
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse('max-width: 760sp'))
        bp.add_setter(self.split, 'collapsed', True)
        bp.add_setter(self.media_heading, 'visible', False)
        bp.add_setter(self.art_stack, 'width-request', 160)
        bp.add_setter(self.art_stack, 'height-request', 160)
        bp.add_setter(self.media_card, 'spacing', 12)
        self.add_breakpoint(bp)
        self.render({})
        self.client = client_factory(self.changed, self.error)
        self.connect('map', lambda *_: self.load_visible())
        self.connect('close-request', self.close_main_window)
        app.update_desktop()

    def register_page(self, name, title, icon, widget):
        self.stack.add_named(widget, name)
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_top=11, margin_bottom=11)
        box.append(Gtk.Image(icon_name=icon))
        box.append(label(title))
        row.set_child(box)
        row.page_name, row.page_title = name, title
        self.nav.append(row)
        self.pages[name] = row

    def page(self, name, title, icon, preferences=False):
        if preferences:
            page = Adw.PreferencesPage(title=title, icon_name=icon)
            self.register_page(name, title, icon, page)
            return page
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=1040, tightening_threshold=760)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, valign=Gtk.Align.START)
        page.add_css_class('unity-content')
        clamp.set_child(page)
        scroll.set_child(clamp)
        self.register_page(name, title, icon, scroll)
        return page

    def heading(self, page, title, description='', action=None):
        box = Gtk.Box(spacing=12)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        text.append(label(title, 'title-1', wrap=True))
        if description:
            text.append(label(description, 'dim-label', wrap=True))
        box.append(text)
        if action:
            box.append(action)
        page.append(box)
        return box

    def group(self, page, title, description=None):
        group = Adw.PreferencesGroup(title=title, description=description or '')
        page.add(group) if isinstance(page, Adw.PreferencesPage) else page.append(group)
        return group

    def button(self, group, title, text, callback, subtitle=None):
        row = Adw.ActionRow(title=title, subtitle=subtitle or '')
        row.set_title_lines(2)
        row.set_subtitle_lines(2)
        button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
        button.connect('clicked', callback)
        row.add_suffix(button)
        row.set_activatable_widget(button)
        group.add(row)
        return button

    def entry(self, group, title):
        entry = Adw.EntryRow(title=title)
        group.add(entry)
        return entry

    def entry_action(self, group, title, icon, callback):
        entry = self.entry(group, title)
        button = icon_button(icon, title, callback, 'flat')
        entry.add_suffix(button)
        return entry, button

    def metric(self, row, icon, title):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.add_css_class('unity-card')
        box.add_css_class('metric-card')
        header = Gtk.Box(spacing=8)
        header.append(Gtk.Image(icon_name=icon))
        header.append(label(title, 'dim-label'))
        box.append(header)
        value = label('Unavailable', 'title-2', wrap=True)
        readings = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        readings.append(value)
        box.append(readings)
        row.append(box)
        return value, readings

    def empty(self, title, description, icon):
        return Adw.StatusPage(title=title, description=description, icon_name=icon)

    def build_pages(self):
        app = self.get_application()
        overview = self.page('overview', 'Overview', 'view-grid-symbolic')
        self.device_heading = label('Your phone, at a glance', 'title-1', wrap=True)
        overview.append(self.device_heading)
        metrics = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12,
                          halign=Gtk.Align.START)
        self.connection_value, _ = self.metric(metrics, 'network-wireless-symbolic', 'Connection')
        self.battery_value, battery_card = self.metric(metrics, 'battery-symbolic', 'Battery')
        self.battery_power = label('', 'dim-label', wrap=True)
        self.battery_power.set_tooltip_text('Net power at the phone battery. Charging power excludes energy used directly by the phone.')
        battery_card.append(self.battery_power)
        overview.append(metrics)
        quick = self.group(overview, 'Quick actions')
        self.find_state = {}
        self.find_button = self.button(quick, 'Find your phone', 'Ring', self.toggle_find_phone,
            'Ring for 30 seconds. Alarm volume is restored after ringing stops.')
        self.desktop_quick = self.button(quick, 'Android desktop (scrcpy)', 'Open desktop', lambda *_: self.start_phone_desktop(),
            'A separate phone desktop with an app launcher and resizable windows.')
        self.samsung_desktop_quick = self.button(quick, 'Samsung DeX (experimental)', 'Open DeX', lambda *_: self.start_phone_desktop('samsung_dex'),
            'Use Samsung’s own secondary-display launcher when available on the phone.')
        self.url_entry, self.url_button = self.entry_action(quick, 'Share a web address', 'send-to-symbolic',
            lambda *_: self.execute('urls', 'open', {'url': self.url_entry.get_text()}))
        self.clip_status = Adw.ActionRow(title='Automatic clipboard sync')
        self.clip_status.set_subtitle_lines(3)
        quick.add(self.clip_status)
        self.url_receive = Adw.ActionRow(title='Received web page', subtitle='No shared URL')
        self.url_receive.set_subtitle_lines(2)
        self.url_open = icon_button('external-link-symbolic', 'Open received web page', self.open_received_url, 'flat')
        self.url_receive.add_suffix(self.url_open)
        quick.add(self.url_receive)
        self.incoming_url = None
        self.clip_receive = label('', 'dim-label', wrap=True, selectable=True)
        quick.add(self.clip_receive)
        activity = self.group(overview, 'Recent activity')
        self.activity_row = Adw.ActionRow(title='You’re all caught up', subtitle='Transfers and actions will appear here.')
        self.activity_row.set_subtitle_lines(2)
        activity.add(self.activity_row)

        notifications = self.page('notifications', 'Notifications', 'preferences-system-notifications-symbolic')
        self.notification_count = label('Phone notifications', 'title-1')
        notifications.append(self.notification_count)
        self.notifications = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        notifications.append(self.notifications)
        self.notifications_empty = self.empty('All caught up', 'Notifications from your phone will appear here.', 'preferences-system-notifications-symbolic')
        notifications.append(self.notifications_empty)


        files = self.page('files', 'Files', 'folder-symbolic')
        self.heading(files, 'Move files between devices', 'Drop files anywhere in Unity to select them, or choose files below.')
        fg = self.group(files, 'Send to device', 'All file types are supported, with no fixed file-size limit.')
        self.file_button = self.button(fg, 'Select files', 'Choose files…', self.choose_file)
        self.pending_file_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.pending_file_list.add_css_class('boxed-list')
        fg.add(self.pending_file_list)
        self.file_send_row = Adw.ActionRow(title='No files selected')
        self.file_send_row.set_subtitle_lines(3)
        self.file_send_button = Gtk.Button(label='Send to device', valign=Gtk.Align.CENTER)
        self.file_send_button.add_css_class('suggested-action')
        self.file_send_button.connect('clicked', self.send_selected_files)
        self.file_send_row.add_suffix(self.file_send_button)
        fg.add(self.file_send_row)
        fg = self.group(files, 'Transfer activity')
        self.file_status = Adw.ActionRow(title='No transfer active')
        self.file_status.set_subtitle_lines(2)
        self.file_open = icon_button('document-open-symbolic', 'Open received file', self.open_received_file, 'flat')
        self.file_status.add_suffix(self.file_open)
        self.received_path = None
        fg.add(self.file_status)
        bg = self.group(files, 'Shared phone folder', 'Only folders you approve on your phone are visible.')
        self.browse_button = self.button(bg, 'Browse phone files', 'Browse', lambda *_: self.execute('browsing', 'list', {'id': ''}, done=self.show_browser))
        self.browser = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.browser.add_css_class('boxed-list')
        bg.add(self.browser)

        apps = self.page('apps', 'Apps', 'application-x-executable-symbolic')
        self.apps_refresh = icon_button('view-refresh-symbolic', 'Refresh phone apps', lambda *_: self.load_apps(True), 'flat')
        self.heading(apps, 'Phone apps on your laptop',
            'Open an app in a resizable window, or launch a complete phone desktop. Apps reflow as you resize.', self.apps_refresh)
        self.desktop_group = desktop = self.group(apps, 'scrcpy desktop modes',
            'A landscape phone workspace with an app launcher, recent-app dock and floating windows on supported phones. Resize or maximize the laptop window to adjust the workspace.')
        self.desktop_start = self.button(desktop, 'Android desktop → laptop', 'Open desktop', lambda *_: self.start_phone_desktop(),
            'Runs on a separate phone display. Uses automatic unlock and the screen-off option below.')
        self.samsung_desktop_start = self.button(desktop, 'Samsung DeX → laptop (experimental)', 'Open DeX', lambda *_: self.start_phone_desktop('samsung_dex'),
            'Uses Samsung DeX Home or One UI’s secondary launcher. Partial-support phones may have limited desktop features.')
        self.samsung_desktop_status = label('Samsung DeX support is detected when the phone connects.', 'dim-label', wrap=True)
        apps.append(self.samsung_desktop_status)
        app_options = self.group(apps, 'App display')
        self.apps_screen_off = Adw.SwitchRow(title='Keep phone display off',
            subtitle='Turn off the phone’s physical screen while an app or phone desktop stays open on your laptop.')
        self.apps_screen_off.set_active(app.preferences['apps_screen_off'])
        self.apps_screen_off.connect('notify::active', lambda row, _: app.set_preference('apps_screen_off', row.get_active())
            if not self.desktop_preferences_updating else None)
        app_options.add(self.apps_screen_off)
        self.apps_unlock_setup = self.button(app_options, 'Automatic phone unlock', 'Set up', lambda *_: self.setup_phone_unlock(),
            'Enable Wake and unlock phone on Android, then save your PIN or password in the desktop keyring.')
        self.apps_stop = self.button(app_options, 'Close the current phone display', 'Stop', lambda *_: self.execute('scrcpy', 'stop'))
        self.apps_status = label('Connect your phone to load apps.', 'dim-label', wrap=True)
        apps.append(self.apps_status)
        self.apps_search = Gtk.SearchEntry(placeholder_text='Search phone apps', hexpand=True)
        self.apps_search.connect('search-changed', lambda *_: self.filter_apps())
        apps.append(self.apps_search)
        self.apps_grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
            min_children_per_line=2, max_children_per_line=6, column_spacing=12, row_spacing=12)
        self.apps_grid.add_css_class('app-grid')
        apps.append(self.apps_grid)
        self.apps_empty = self.empty('Your phone apps',
            'Enable Phone apps and Phone screen and control (scrcpy) on Android, then start Shizuku.', 'application-x-executable-symbolic')
        apps.append(self.apps_empty)

        photos = self.page('photos', 'Gallery', 'image-x-generic-symbolic')
        self.photos_button = Gtk.Button(label='Open Unity Gallery', halign=Gtk.Align.START)
        self.photos_button.add_css_class('suggested-action')
        self.photos_button.connect('clicked', self.open_gallery)
        self.heading(photos, 'Unity Gallery', 'Browse photos and videos in the dedicated gallery app.')
        photos.append(self.empty('Photos and videos have a new home',
            'Unity Gallery loads thumbnails as you browse. Open an item to view the original and its information. Only Download keeps a permanent copy.',
            'image-x-generic-symbolic'))
        photos.append(self.photos_button)

        devices = self.page('devices', 'Devices', 'computer-symbolic')
        self.heading(devices, 'Connected devices', 'See the accessories connected to your laptop and phone.',
            icon_button('view-refresh-symbolic', 'Refresh devices', self.refresh_peripherals, 'flat'))
        self.laptop_peripheral_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.phone_peripheral_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        devices.append(self.laptop_peripheral_box)
        devices.append(self.phone_peripheral_box)
        bluetooth_access = self.group(devices, 'Bluetooth control')
        self.bluetooth_access_row = Adw.SwitchRow(title='Allow this phone to control Bluetooth',
            subtitle='The selected phone can connect laptop accessories and change their audio modes.')
        self.bluetooth_access_row.set_subtitle_lines(3)
        self.bluetooth_access_row.connect('notify::active', self.toggle_bluetooth_control)
        bluetooth_access.add(self.bluetooth_access_row)

        connectivity = self.page('connectivity', 'Connectivity', 'network-wireless-symbolic')
        self.heading(connectivity, 'Your phone connections',
            'Mobile hotspot and Bluetooth devices are reported by your phone. Enable Phone connectivity and Nearby devices in Unity on Android.')
        radio = self.group(connectivity, 'Phone Mobile Hotspot',
            'Share your phone’s internet using your Samsung hotspot routines. The switch shows the state last reported by the phone.')
        self.phone_hotspot = Adw.SwitchRow(title='Mobile Hotspot', subtitle='Connect and enable Phone connectivity on your phone.')
        self.phone_hotspot.set_subtitle_lines(3)
        self.phone_hotspot.connect('notify::active', self.toggle_phone_hotspot)
        radio.add(self.phone_hotspot)
        self.hotspot_choices = Adw.ActionRow(title='Set Mobile Hotspot',
            subtitle='Hotspot state is unavailable. Send an explicit on or off request.')
        self.hotspot_choices.set_subtitle_lines(3)
        choices = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        self.hotspot_on_button = Gtk.Button(label='On'); self.hotspot_off_button = Gtk.Button(label='Off')
        self.hotspot_on_button.connect('clicked', lambda *_: self.request_phone_hotspot(True))
        self.hotspot_off_button.connect('clicked', lambda *_: self.request_phone_hotspot(False))
        choices.append(self.hotspot_on_button); choices.append(self.hotspot_off_button)
        self.hotspot_choices.add_suffix(choices); radio.add(self.hotspot_choices)
        self.connectivity_refresh = self.button(radio, 'Update phone connections', 'Refresh',
            lambda *_: self.execute('phone_connectivity', 'refresh'))
        self.phone_bluetooth_group = self.group(connectivity, 'Bluetooth devices connected to your phone',
            'Turn a connected device off below to request its disconnection. Create its device-specific routine on the phone first.')
        self.phone_bluetooth_hint = Adw.ActionRow(title='No phone connection report',
            subtitle='Connect and enable Phone connectivity in Unity on Android.')
        self.phone_bluetooth_hint.set_subtitle_lines(3)
        self.phone_bluetooth_group.add(self.phone_bluetooth_hint)
        self.connectivity_status = label('', 'dim-label', wrap=True)
        connectivity.append(self.connectivity_status)

        media = self.page('media', 'Media', 'multimedia-player-symbolic')
        audio_group = Adw.PreferencesGroup(title='Audio routing',
            description='Wi-Fi sends stereo; Bluetooth sends mono. Both links stay connected.')
        self.audio_route = Adw.SwitchRow(title='Play laptop audio on this phone',
            subtitle='Enable Phone and laptop audio in the phone’s Media page, then connect.')
        self.audio_route.set_subtitle_lines(3)
        self.audio_route.set_title_lines(2)
        self.audio_route.set_sensitive(False)
        self.audio_route.connect('notify::active', self.toggle_audio_route)
        self.audio_updating = False
        self.audio_pending = False
        self.audio_pending_operation = None
        self.audio_state = {}
        self.audio_transport = Adw.ComboRow(title='Audio connection', use_subtitle=True,
            model=Gtk.StringList.new(['Automatic', 'Wi-Fi / LAN', 'Bluetooth']))
        self.audio_transport.set_tooltip_text('Automatic prefers Wi-Fi and uses Bluetooth when Wi-Fi is disconnected.')
        self.audio_transport.set_selected(['auto', 'lan', 'bluetooth'].index(app.preferences['audio_transport']))
        self.audio_transport.connect('notify::selected', lambda row, _: app.set_preference('audio_transport',
            ['auto', 'lan', 'bluetooth'][row.get_selected()]) if not self.desktop_preferences_updating else None)
        audio_group.add(self.audio_transport)
        audio_group.add(self.audio_route)
        self.phone_audio_route = Adw.SwitchRow(title='Play phone audio on this laptop',
            subtitle='Approve media audio capture on the phone each time. Some apps block capture.')
        self.phone_audio_route.set_subtitle_lines(3)
        self.phone_audio_route.set_title_lines(2)
        self.phone_audio_route.set_sensitive(False)
        self.phone_audio_route.connect('notify::active', self.toggle_audio_route)
        audio_group.add(self.phone_audio_route)
        inputs = Adw.PreferencesGroup(title='Phone camera and microphone',
            description='Remember access once in the phone’s Media page, then start sharing here and select the Unity device in any camera app, call app, or system settings. Sharing keeps running when this window is closed. Wi-Fi / LAN required.')
        self.input_rows = {}
        self.input_state = {}
        self.input_updating = False
        self.camera_facing = Adw.ComboRow(title='Phone camera lens', use_subtitle=True,
            model=Gtk.StringList.new(['Back camera', 'Front camera']))
        inputs.add(self.camera_facing)
        for kind, title in (('camera', 'Use phone as laptop camera'), ('microphone', 'Use phone as laptop microphone')):
            row = Adw.SwitchRow(title=title, subtitle='Enable Phone ' + kind + ' in the phone’s Media page, then connect.')
            row.set_subtitle_lines(3)
            row.set_sensitive(False)
            row.connect('notify::active', self.toggle_phone_input, kind)
            self.input_rows[kind] = row
            inputs.add(row)
        self.button(inputs, 'Laptop camera support', 'Setup', lambda *_: self.phone_camera_setup())
        media.append(inputs)
        media.append(audio_group)
        sound_group = self.group(media, 'Device volume')
        self.sound_widgets = {}
        self.sound_pending = {}
        self.sound_state = {}
        for source, title in [('desktop', 'Laptop output volume'), ('phone', 'Phone media volume')]:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=14, margin_end=14, margin_top=12, margin_bottom=12)
            row = Gtk.Box(spacing=12)
            heading = label(title, 'heading', hexpand=True, wrap=True)
            level = label('Unavailable', 'dim-label')
            mute = icon_button('audio-volume-high-symbolic', 'Mute ' + ('laptop' if source == 'desktop' else 'phone'), lambda _, s=source: self.mute_sound(s), 'flat')
            row.append(heading); row.append(level); row.append(mute); box.append(row)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            scale.set_draw_value(False)
            scale.set_tooltip_text(title)
            scale.connect('change-value', self.change_sound, source)
            box.append(scale)
            hint = label('', 'caption', wrap=True)
            box.append(hint)
            sound_group.add(box)
            self.sound_widgets[source] = {'scale': scale, 'mute': mute, 'level': level, 'hint': hint}
        outputs_group = self.group(media, 'Phone media output', 'Choose where normal phone music and videos play. Call audio is managed in Unity Phone.')
        self.phone_media_output = Adw.ComboRow(title='Output device',model=Gtk.StringList.new(['Connect your phone']))
        self.phone_media_output_options = []
        self.phone_media_output_signature = None
        self.phone_media_output_pending = False
        self.phone_media_output_apply = Gtk.Button(label='Use output',valign=Gtk.Align.CENTER)
        self.phone_media_output_apply.connect('clicked',self.select_phone_media_output)
        self.phone_media_output.add_suffix(self.phone_media_output_apply)
        refresh_output = icon_button('view-refresh-symbolic','Refresh phone media outputs',lambda *_:self.execute('sound','outputs',{'source':'phone'},done=lambda _:None),'flat')
        self.phone_media_output.add_suffix(refresh_output)
        outputs_group.add(self.phone_media_output)
        self.media_heading = self.heading(media, 'Now playing', 'Choose a player on your laptop or phone.')
        players_group = self.group(media, 'Players')
        self.media_picker = Adw.ComboRow(title='Player', model=Gtk.StringList.new(['No active players']))
        players_group.add(self.media_picker)
        self.media_players = []
        self.media_selection = None
        self.media_model_signature = None
        self.media_picker_updating = False
        self.media_picker.connect('notify::selected', self.select_media_player)
        self.media_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.media_card.add_css_class('unity-card')
        self.media_card.add_css_class('media-card')
        player_clamp = Adw.Clamp(maximum_size=680, tightening_threshold=440)
        player_clamp.set_child(self.media_card)
        media.append(player_clamp)
        self.media_source = label('Phone media', 'dim-label')
        self.media_source.add_css_class('caption')
        self.media_card.append(self.media_source)
        self.art_stack = Gtk.Stack(halign=Gtk.Align.CENTER, width_request=220, height_request=220)
        self.art_stack.add_css_class('artwork')
        self.art_stack.set_overflow(Gtk.Overflow.HIDDEN)
        self.art_picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        self.art_stack.add_named(self.art_picture, 'image')
        self.art_stack.add_named(Gtk.Image(icon_name='audio-x-generic-symbolic', pixel_size=72), 'empty')
        self.media_card.append(self.art_stack)
        self.media_title = label('Nothing playing', 'title-1', wrap=True, justify=Gtk.Justification.CENTER, halign=Gtk.Align.CENTER)
        self.media_artist = label('Start playback on your laptop or phone.', 'dim-label', wrap=True, halign=Gtk.Align.CENTER)
        self.media_album = label('', 'dim-label', wrap=True, halign=Gtk.Align.CENTER)
        self.media_album.add_css_class('caption')
        for widget in (self.media_title, self.media_artist, self.media_album):
            self.media_card.append(widget)
        progress = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.media_seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.media_seek.set_draw_value(False)
        self.media_seek.connect('change-value', self.seek_media)
        progress.append(self.media_seek)
        self.media_waiting = Gtk.ProgressBar(visible=False)
        self.media_waiting.set_tooltip_text('Waiting for the player to publish the track duration')
        progress.append(self.media_waiting)
        timebox = Gtk.Box()
        self.media_elapsed = label('0:00', 'dim-label', hexpand=True)
        self.media_duration = label('0:00', 'dim-label')
        self.media_elapsed.add_css_class('caption')
        self.media_duration.add_css_class('caption')
        timebox.append(self.media_elapsed)
        timebox.append(self.media_duration)
        progress.append(timebox)
        self.media_card.append(progress)
        controls = Gtk.Box(spacing=20, halign=Gtk.Align.CENTER)
        self.media_previous = icon_button('media-skip-backward-symbolic', 'Previous track', lambda *_: self.media_action('previous'), 'circular')
        self.media_toggle = icon_button('media-playback-start-symbolic', 'Play', self.toggle_media, 'suggested-action')
        self.media_toggle.add_css_class('player-primary')
        self.media_next = icon_button('media-skip-forward-symbolic', 'Next track', lambda *_: self.media_action('next'), 'circular')
        for button in (self.media_previous, self.media_toggle, self.media_next):
            button.add_css_class('player-control')
            controls.append(button)
        self.media_card.append(controls)
        self.media_info = label('No active session', 'dim-label', halign=Gtk.Align.CENTER)
        self.media_info.add_css_class('caption')
        self.media_card.append(self.media_info)
        self.media_state = {}
        self.media_sample_at = time.monotonic()
        self.media_tick_source = None
        self.connect('realize', lambda *_: self.start_media_clock())
        self.connect('unrealize', lambda *_: self.stop_media_clock())
        self.art_key = None

        ring = self.group(media, 'Phone sound')
        self.ringer_combo = Adw.ComboRow(title='Ringer mode', model=Gtk.StringList.new(['Normal', 'Vibrate', 'Silent', 'DND', 'DND off']))
        ring.add(self.ringer_combo)
        self.ringer_button = self.button(ring, 'Apply mode', 'Apply', lambda *_: self.execute('ringer', 'set',
            {'mode': ['normal', 'vibrate', 'silent', 'dnd', 'off'][self.ringer_combo.get_selected()]}))
        internet = self.group(connectivity, 'Phone internet sharing')
        self.hotspot_button = self.button(internet, 'Phone internet sharing', 'Request', lambda *_: self.execute('hotspot', 'request_settings'), 'Review internet sharing settings on your phone.')
        self.routines_group = self.group(connectivity, 'Samsung Routines',
            'Set up keyword routines in Unity on your phone. Samsung runs the actions; Unity confirms only that the trigger was sent.')
        self.routine_buttons = []
        for title, action, subtitle in [
                ('Mobile hotspot on', 'hotspot_on', 'UNITY_HOTSPOT_ON'),
                ('Mobile hotspot off', 'hotspot_off', 'UNITY_HOTSPOT_OFF'),
                ('Disconnect Bluetooth device', 'disconnect_bluetooth', 'The specific device is selected in your Samsung routine.')]:
            self.routine_buttons.append(self.button(self.routines_group, title, 'Send trigger',
                lambda *_, action=action: self.execute('samsung_routines', action), subtitle))
        self.routines_group.set_visible(False)

        remote = self.page('remote', 'Remote Control', 'input-keyboard-symbolic')
        self.heading(remote, 'A little closer to your phone', 'Lock devices, share screens, and type on your phone.')
        lock = self.group(remote, 'Device locking')
        self.lock_phone_button = self.button(lock, 'Lock this phone', 'Lock phone',
            lambda *_: self.execute('lock', 'lock'), 'Enable Remote device locking and activate phone locking in Android’s Features page.')
        self.unlock_phone_button = self.button(lock, 'Wake and unlock phone', 'Unlock',
            lambda *_: self.unlock_phone(),
            'Uses your saved credential when configured. Enable Wake and unlock phone in the phone’s Remote control page.')
        self.unlock_setup_button = self.button(lock, 'Automatic phone unlock', 'Set up', lambda *_: self.setup_phone_unlock(),
            'Save or remove this phone’s PIN/password in your desktop keyring.')
        self.unlock_pending = False
        self.mirror_pending = False
        mirror = self.group(remote, 'Screen sharing', 'Start Shizuku and enable Phone screen and control (scrcpy) in the phone’s Screen sharing page. No repeated capture prompt.')
        self.scrcpy_control = Adw.SwitchRow(title='Control phone from laptop', subtitle='Use the laptop keyboard, mouse and touchpad in the scrcpy window.')
        self.scrcpy_control.set_active(True)
        mirror.add(self.scrcpy_control)
        self.scrcpy_start = self.button(mirror, 'Phone screen → computer', 'Open scrcpy',
            lambda *_: self.start_screen('phone'))
        self.scrcpy_stop = self.button(mirror, 'End phone screen sharing', 'Stop', lambda *_: self.stop_screen_sharing())
        self.scrcpy_status = Adw.ActionRow(title='scrcpy stopped')
        mirror.add(self.scrcpy_status)
        self.scrcpy_state = {}
        screens = self.group(remote, 'Computer screen and compatibility modes', 'Desktop capture asks for approval unless unattended sharing is configured on GNOME or KDE. Phone compatibility capture asks each time.')
        self.share_desktop_button = self.button(screens, 'Computer screen → phone', 'Share', lambda *_: self.start_screen('desktop'))
        self.screen_control_switch = Adw.SwitchRow(title='Control computer from phone', subtitle='Share keyboard and mouse access through desktop approval or configured unattended sharing.')
        self.screen_control_switch.set_active(True)
        screens.add(self.screen_control_switch)
        self.screen_blank_switch = Adw.SwitchRow(title='Use phone as main display', subtitle='Make the phone the primary monitor and disable the laptop panel after the viewer opens. Restore the previous display layout when sharing stops.')
        self.screen_blank_switch.set_subtitle_lines(3)
        screens.add(self.screen_blank_switch)
        self.screen_extend_switch = Adw.SwitchRow(title='Use phone as extended display',
            subtitle='Add a separate desktop beside the laptop display. Both screens stay on.')
        self.screen_extend_switch.set_subtitle_lines(3)
        screens.add(self.screen_extend_switch)
        self.screen_extend_switch.connect('notify::active', lambda row, _: self.screen_blank_switch.set_active(False) if row.get_active() else None)
        self.screen_blank_switch.connect('notify::active', lambda row, _: self.screen_extend_switch.set_active(False) if row.get_active() else None)
        def control_changed(row, _):
            self.screen_blank_switch.set_sensitive(row.get_active())
            if not row.get_active(): self.screen_blank_switch.set_active(False)
        self.screen_control_switch.connect('notify::active', control_changed)
        self.view_phone_button = self.button(screens, 'Phone screen with Android approval', 'View', lambda *_: self.start_legacy_phone_screen())
        self.stop_screen_button = self.button(screens, 'End screen sharing', 'Stop', lambda *_: self.stop_screen_sharing())
        self.laptop_display_button = self.button(screens, 'Laptop display', 'Turn off', self.toggle_laptop_display,
            'Restore the display at any time. Ending sharing or losing the connection also restores it.')
        self.screen_status = Adw.ActionRow(title='No screen share', subtitle='Enable Screen sharing in the phone’s Screen sharing page, then connect.')
        self.screen_status.set_subtitle_lines(3)
        screens.add(self.screen_status)
        self.screen_state = {}
        self.screen_viewer = None
        self.screen_picture = None
        self.screen_fetching = False
        self.screen_sequence = 0
        self.screen_epoch = 0
        rg = self.group(remote, 'Phone input', 'Enable Remote keyboard and touch in the phone’s Remote control page. Allow Unity in Shizuku, or use Unity’s keyboard and remote touch access. Unicode typing uses Unity’s keyboard.')
        self.remote_text, self.remote_button = self.entry_action(rg, 'Text to type', 'input-keyboard-symbolic',
            lambda *_: self.execute('remote_input', 'text', {'text': self.remote_text.get_text()}))
        self.pad = Gtk.DrawingArea(content_height=200)
        self.pad.set_tooltip_text('Phone touch surface: drag to swipe, click to tap')
        self.pad.set_accessible_role(Gtk.AccessibleRole.GROUP)
        self.pad.set_draw_func(self.draw_pad)
        rg.add(self.pad)
        drag = Gtk.GestureDrag()
        drag.connect('drag-begin', self.drag_begin)
        drag.connect('drag-end', self.drag_end)
        self.pad.add_controller(drag)
        firefox = self.page('firefox', 'Firefox', 'web-browser-symbolic')
        self.heading(firefox, 'Continue in Firefox', 'See saved pages and restore your place in Firefox on this computer.')
        connection = self.group(firefox, 'Connection')
        self.firefox_connection = Adw.ActionRow()
        self.firefox_connection.set_use_markup(False)
        self.firefox_connection.set_title('Firefox extension')
        self.firefox_connection.set_subtitle('Enable the Firefox extension in Settings, then connect from its Settings & privacy page.')
        self.firefox_connection.set_subtitle_lines(3)
        connection.add(self.firefox_connection)
        saved = self.group(firefox, 'Saved pages', 'Full checkpoints and approved form values stay in Firefox. Summaries are removed when the browser disconnects.')
        self.firefox_contexts = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.firefox_contexts.add_css_class('boxed-list')
        saved.add(self.firefox_contexts)
        settings = self.page('settings', 'Settings', 'preferences-system-symbolic', preferences=True)
        desktop = self.group(settings, 'Desktop and menus')
        self.background_switch = Adw.SwitchRow(title='Keep Unity in the top bar',
            subtitle='Keep the indicator and quick actions available after closing the window.')
        self.background_switch.set_active(app.preferences['keep_running'])
        self.background_switch.connect('notify::active', lambda row, _: app.set_preference('keep_running', row.get_active())
            if not self.desktop_preferences_updating else None)
        desktop.add(self.background_switch)
        self.indicator_status_switch = Adw.SwitchRow(title='Show phone status in the indicator',
            subtitle='Show the selected phone, connection and battery above the quick actions.')
        self.indicator_status_switch.set_active(app.preferences['show_status'])
        self.indicator_status_switch.connect('notify::active', lambda row, _: app.set_preference('show_status', row.get_active())
            if not self.desktop_preferences_updating else None)
        desktop.add(self.indicator_status_switch)
        self.appearance_combo = Adw.ComboRow(title='Appearance', model=Gtk.StringList.new(['System', 'Light', 'Dark']))
        self.appearance_combo.set_selected(['system', 'light', 'dark'].index(app.preferences['appearance']))
        self.appearance_combo.connect('notify::selected', lambda row, _: app.set_preference('appearance',
            ['system', 'light', 'dark'][row.get_selected()]) if not self.desktop_preferences_updating else None)
        desktop.add(self.appearance_combo)
        phone_notifications = self.group(settings, 'Phone notifications')
        self.code_copy_switch = Adw.SwitchRow(title='Automatically copy verification codes',
            subtitle='Copy codes from new phone notifications and SMS to this laptop’s clipboard.')
        self.code_copy_switch.set_sensitive(False)
        self.code_copy_switch.connect('notify::active', self.toggle_notification_code_copy)
        phone_notifications.add(self.code_copy_switch)
        browser = self.group(settings, 'Firefox companion')
        self.firefox_switch = Adw.SwitchRow(title='Enable Firefox extension', subtitle='Allow the Session Continuity extension to share saved-page summaries and receive restore requests on this computer.')
        self.firefox_switch.set_subtitle_lines(3)
        self.firefox_switch.set_sensitive(False)
        self.firefox_switch.connect('notify::active', self.toggle_firefox)
        browser.add(self.firefox_switch)
        security = self.group(settings, 'Privacy and access')
        self.access_row = Adw.ActionRow(title='App access', subtitle='Checking access…')
        self.access_row.set_subtitle_lines(3)
        self.access_button = Gtk.Button(label='Allow access', valign=Gtk.Align.CENTER)
        self.access_button.connect('clicked', self.authorize_this_app)
        self.access_button.set_sensitive(False)
        self.access_row.add_suffix(self.access_button)
        security.add(self.access_row)
        pairing = self.group(settings, 'Pair devices')
        self.discovery_button = self.button(pairing, 'Open pairing for Wi-Fi or Bluetooth', 'Pair', self.discover)
        self.pair_info = label('Pairing is closed', 'dim-label', wrap=True, selectable=True)
        pairing.add(self.pair_info)
        self.pair_requests = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        pairing.add(self.pair_requests)
        self.unpair_button = self.button(pairing, 'Remove selected device', 'Unpair', self.unpair)
        self.cap_group = self.group(settings, 'Permissions and capabilities', 'Features depend on the permissions and support available on your phone.')
        self.cap_rows = []
        self.nav.select_row(self.pages['overview'])

    def fetch_notification_code_copy(self):
        if self.authorized and not self.code_copy_pending:
            self.code_copy_revision += 1
            revision = self.code_copy_revision

            def finished(value):
                if revision == self.code_copy_revision:
                    self.render_notification_code_copy(value)

            self.client.call(ROOT, 'org.unityconnect.Manager1', 'NotificationCodeCopy',
                done=finished, failed=lambda _: finished(None))

    def render_notification_code_copy(self, enabled):
        self.notification_code_copy = enabled if self.authorized else None
        self.code_copy_switch.set_active(bool(self.notification_code_copy))
        self.code_copy_switch.set_sensitive(self.notification_code_copy is not None and not self.code_copy_pending)

    def toggle_notification_code_copy(self, row, _):
        enabled = row.get_active()
        if (not self.authorized or self.code_copy_pending or self.notification_code_copy is None
                or enabled == self.notification_code_copy):
            return
        self.code_copy_pending = True
        self.code_copy_revision += 1
        row.set_sensitive(False)

        def finished(value):
            self.code_copy_pending = False
            self.render_notification_code_copy(value)
            self.fetch_notification_code_copy()

        def failed(message):
            finished(self.notification_code_copy)
            self.error(message)

        self.client.call(ROOT, 'org.unityconnect.Manager1', 'SetNotificationCodeCopy', '(b)', (enabled,),
            done=lambda _: finished(enabled), failed=failed)

    def toggle_firefox(self, row, _):
        if self.firefox_updating or not self.authorized:
            return
        row.set_sensitive(False)
        def failed(message):
            self.render_firefox(json.dumps(self.firefox_status))
            self.error(message)
        self.client.call(ROOT, 'org.unityconnect.Manager1', 'SetFirefoxEnabled', '(b)', (row.get_active(),),
                         lambda _: self.fetch_firefox(), failed=failed)

    def fetch_firefox(self):
        if self.authorized:
            self.client.manager('FirefoxStatus', done=self.render_firefox)

    def restore_firefox(self, profile_id, context_id=''):
        if not self.authorized:
            return
        self.client.manager('RestoreFirefoxContext', '(ss)', (profile_id, context_id),
                            lambda _: self.fetch_firefox())

    def render_firefox(self, payload):
        status = json.loads(payload) if self.authorized else {}
        self.firefox_status = status
        self.firefox_updating = True
        self.firefox_switch.set_active(bool(status.get('enabled')))
        self.firefox_switch.set_sensitive(self.authorized)
        self.firefox_updating = False
        profiles = status.get('profiles', []) if status.get('enabled') else []
        count = len(profiles)
        subtitle = status.get('error') or ('Connected to Firefox' if count else
            'In the extension, open Settings & privacy and turn on Connect to Unity Linux.' if status.get('enabled') else
            'Enable Firefox extension in Unity Settings to connect.')
        if not self.authorized:
            subtitle = 'Allow this app access to see Firefox summaries and use restore controls.'
        self.firefox_connection.set_subtitle(subtitle)
        self.get_application().update_desktop()
        signature = json.dumps([self.authorized, status], sort_keys=True)
        if signature == self.firefox_signature:
            return
        self.firefox_signature = signature
        self.clear(self.firefox_contexts)
        for index, profile in enumerate(profiles, 1):
            summary = profile.get('summary', {})
            active_id = summary.get('activeId')
            header = Adw.ActionRow(title=f'Firefox profile {index}', subtitle='Tracking' if summary.get('tracking') else 'Tracking paused')
            header.set_use_markup(False)
            last = profile.get('last_result') or {}
            if last.get('note'):
                header.set_subtitle(last['note'] + ' · ' + summary.get('restoreState', 'idle'))
            restore = Gtk.Button(label='Restore last active', valign=Gtk.Align.CENTER)
            restore.set_sensitive(bool(active_id))
            restore.connect('clicked', lambda _, p=profile['id']: self.restore_firefox(p))
            header.add_suffix(restore)
            self.firefox_contexts.append(header)
            for context in summary.get('contexts', []):
                details = []
                if context['id'] == active_id:
                    details.append('Last active')
                for media in context.get('media', []):
                    details.append(f"{media['kind'].title()} at {call_duration(media['time'])}")
                if context.get('scrollProgress') is not None:
                    details.append(f"Read {round(context['scrollProgress'] * 100)}%")
                if context.get('closed'):
                    details.append('Closed')
                row = Adw.ActionRow()
                row.set_use_markup(False)
                row.set_title(context['url'])
                row.set_subtitle(' · '.join(details) or 'Saved page')
                row.set_title_lines(2)
                row.set_subtitle_lines(2)
                button = Gtk.Button(label='Restore', valign=Gtk.Align.CENTER)
                button.set_sensitive(not context.get('closed'))
                button.connect('clicked', lambda _, p=profile['id'], c=context['id']: self.restore_firefox(p, c))
                row.add_suffix(button)
                self.firefox_contexts.append(row)
        if not profiles:
            empty = Adw.ActionRow()
            empty.set_use_markup(False)
            empty.set_title('No Firefox pages connected')
            empty.set_subtitle(subtitle)
            empty.set_subtitle_lines(3)
            self.firefox_contexts.append(empty)

    def close_main_window(self, *_):
        if self.get_application().keep_in_background(self):
            self.set_visible(False)
            return True
        return False

    def draw_pad(self, area, cr, width, height):
        cr.set_source_rgba(0.5, 0.5, 0.5, 0.10)
        cr.rectangle(0, 0, width, height)
        cr.fill()
        cr.set_source_rgba(0.5, 0.5, 0.5, 0.8)
        cr.move_to(20, height / 2)
        cr.show_text('Drag to swipe on phone')

    def drag_begin(self, gesture, x, y):
        self.drag_start = (x, y)

    def drag_end(self, gesture, dx, dy):
        w, h = max(1, self.pad.get_width()), max(1, self.pad.get_height())
        x, y = self.drag_start
        clamp = lambda n: max(0.0, min(1.0, n))
        self.execute('remote_input', 'tap' if abs(dx) + abs(dy) < 5 else 'swipe',
            {'x': clamp(x / w), 'y': clamp(y / h), 'end_x': clamp((x + dx) / w), 'end_y': clamp((y + dy) / h)})

    def navigate(self, box, row):
        if not row:
            return
        self.stack.set_visible_child_name(row.page_name)
        self.title.set_title(row.page_title)
        self.split.set_show_content(True)
        if hasattr(self, 'client'):
            self.load_visible()

    def load_visible(self):
        page = self.stack.get_visible_child_name()
        if page == 'apps':
            self.load_apps()
            self.pump_app_icons()
        if page == 'devices' and self.get_mapped() and not self.peripheral_poll:
            self.fetch_laptop_peripherals()
            self.peripheral_poll = GLib.timeout_add_seconds(5, self.poll_peripherals)

    def poll_peripherals(self):
        if not self.get_mapped() or self.stack.get_visible_child_name() != 'devices':
            self.peripheral_poll = None
            return False
        self.fetch_laptop_peripherals()
        return True

    def refresh_peripherals(self, *_):
        self.fetch_laptop_peripherals()
        if self.enabled('peripherals'):
            self.execute('peripherals', 'refresh')

    def fetch_laptop_peripherals(self):
        if not self.authorized or self.laptop_scan_pending or self.laptop_peripheral_pending:
            return
        self.laptop_scan_pending = True
        revision = self.laptop_peripheral_revision

        def finished(snapshot=None, error=''):
            self.laptop_scan_pending = False
            if self.authorized and revision == self.laptop_peripheral_revision and not self.laptop_peripheral_pending:
                self.laptop_peripherals = json.loads(snapshot) if snapshot else None
                self.laptop_scan_error = error
                self.render_peripherals()

        self.client.call(ROOT, 'org.unityconnect.Manager1', 'GetPeripherals', done=finished,
            failed=lambda message: finished(error=message))

    def laptop_peripheral_action(self, action, data):
        if not self.authorized or self.laptop_peripheral_pending:
            return
        self.laptop_peripheral_pending = True
        self.laptop_peripheral_revision += 1
        self.render_peripherals()

        def finished(snapshot=None, error=None):
            self.laptop_peripheral_pending = False
            if error:
                self.toasts.add_toast(Adw.Toast(title=error))
            elif self.authorized:
                self.laptop_peripherals = json.loads(snapshot)
            self.render_peripherals()
            if error:
                self.fetch_laptop_peripherals()

        self.client.call(ROOT, 'org.unityconnect.Manager1', 'ControlPeripherals', '(ss)',
            (action, json.dumps(data)), finished, failed=lambda error: finished(error=error))

    def phone_peripheral_action(self, path, generation, action, data):
        if (path != self.path or generation != self.generation or not self.enabled('peripherals')
                or self.phone_peripheral_pending is not None):
            return
        if action != 'headset_settings' and not self.phone_peripherals.get('control'):
            return
        if 'id' in data and not any(device['id'] == data['id'] for device in self.phone_peripherals.get('devices', [])):
            return
        token = (path, generation)
        self.phone_peripheral_pending = token
        self.render_peripherals()

        def finished(_):
            if self.phone_peripheral_pending == token:
                self.phone_peripheral_pending = None
                self.render_peripherals()

        self.execute('peripherals', action, data, done=finished)

    def toggle_bluetooth_control(self, row, _):
        if self.bluetooth_permission_updating or not self.authorized or not self.path:
            return
        self.client.call(self.path, 'org.unityconnect.Device1', 'SetBluetoothControl', '(b)',
            (row.get_active(),), failed=lambda message: (self.render_peripherals(), self.error(message)))

    def render_peripherals(self):
        if not self.authorized:
            self.laptop_peripherals = None
            self.laptop_scan_error = ''
        laptop = self.laptop_peripherals or {}
        peer = self.devices.get(self.path, {})
        self.bluetooth_permission_updating = True
        self.bluetooth_access_row.set_active(self.laptop_bluetooth_allowed)
        self.bluetooth_access_row.set_sensitive(bool(self.authorized and peer.get('Connected')))
        self.bluetooth_permission_updating = False
        if self.phone_peripheral_pending != (self.path, self.generation):
            self.phone_peripheral_pending = None
        laptop_message = ('Allow Unity access to list laptop devices.' if not self.authorized else
            self.laptop_scan_error or ('Checking the laptop for connected devices…' if not laptop else
                'No supported accessories detected. The hardware inventory is incomplete.' if laptop.get('partial') else
                'No external devices connected.'))
        self.render_peripheral_group(self.laptop_peripheral_box, 'Laptop', laptop.get('name') or GLib.get_host_name(),
            laptop, laptop_message, local=True)

        phone = self.phone_peripherals if self.enabled('peripherals') else {}
        capability = self.capabilities.get('peripherals', {})
        if not peer.get('Connected'):
            phone_message = 'Connect your phone to see its accessories.'
        elif not self.authorized:
            phone_message = 'Allow Unity access to list phone devices.'
        elif not self.enabled('peripherals'):
            phone_message = ('Enable Connected devices in Unity on your phone and in laptop Settings.'
                if capability.get('status') == 'disabled' else 'Update Unity on your phone to share its connected devices.')
        elif not phone:
            phone_message = 'Waiting for the phone’s device list…'
        else:
            phone_message = 'No external devices connected.'
        self.render_peripheral_group(self.phone_peripheral_box, 'Phone', phone.get('name') or peer.get('Name'),
            phone, phone_message)

    def render_peripheral_group(self, box, host, name, inventory, empty, local=False):
        busy = self.laptop_peripheral_pending if local else self.phone_peripheral_pending is not None
        legacy = not local and self.capabilities.get('peripherals', {}).get('revision', 0) < 2
        signature = (name, inventory, empty, busy, None if local else (self.path, self.generation, legacy))
        if self.peripheral_signatures.get(host) == signature:
            return
        self.peripheral_signatures[host] = signature
        self.clear(box)
        group = self.group(box, f'{host} · {name}' if name else host)
        devices = inventory.get('devices', [])
        controls = inventory.get('control', local)
        path, generation = self.path, self.generation
        apply = self.laptop_peripheral_action if local else (
            lambda action, data: self.phone_peripheral_action(path, generation, action, data))
        if inventory.get('scan'):
            self.button(group, 'Discover nearby Bluetooth accessories', 'Scan',
                lambda *_: apply('bluetooth_scan', {})).set_sensitive(not busy)
        if not devices:
            group.add(Adw.ActionRow(title=empty, title_lines=3, use_markup=False))
        if not local and inventory and not controls and not legacy:
            group.add(Adw.ActionRow(title='Phone Bluetooth control',
                subtitle='Allow paired computers to control Bluetooth in Devices on your phone.',
                subtitle_lines=3, use_markup=False))
        kinds = {'audio': ('Headphones / audio', 'audio-headphones-symbolic'),
            'mouse': ('Mouse', 'input-mouse-symbolic'), 'keyboard': ('Keyboard', 'input-keyboard-symbolic'),
            'webcam': ('Webcam', 'camera-web-symbolic'), 'storage': ('USB storage', 'drive-removable-media-symbolic'),
            'bluetooth': ('Bluetooth device', 'bluetooth-symbolic')}
        transports = {'bluetooth': 'Bluetooth (wireless)', 'usb': 'USB', 'wired': 'Wired', 'external': 'External'}
        mode_titles = {'media': 'Media audio', 'calls': 'Phone calls', 'media_calls': 'Media audio and calls',
            'le_audio': 'Media audio and calls', 'off': 'Off'}
        for device in devices:
            kind, icon = kinds[device['kind']]
            subtitle = f"{kind} · {transports[device['transport']]}"
            connected, paired = device.get('connected'), device.get('paired')
            if connected is True:
                subtitle += ' · Connected'
            elif paired is True:
                subtitle += ' · Paired' if connected is None else ' · Paired · Disconnected'
            elif paired is False:
                subtitle += ' · Nearby'
            modes = device.get('modes', []) if controls else []
            profiles = device.get('profiles', {}) if controls else {}
            row_type = Adw.ExpanderRow if len(modes) > 1 or profiles else Adw.ActionRow
            row = row_type(title=device['name'], subtitle=subtitle, use_markup=False)
            if len(modes) > 1:
                selector = Adw.ComboRow(title='Audio mode', model=Gtk.StringList.new([mode_titles[mode] for mode in modes]))
                current = device.get('mode')
                selector.set_selected(modes.index(current) if current in modes else Gtk.INVALID_LIST_POSITION)
                selector.connect('notify::selected', lambda widget, _, d=device['id'], m=modes:
                    apply('headset_mode', {'id': d, 'mode': m[widget.get_selected()]})
                    if widget.get_selected() < len(m) else None)
                row.add_row(selector)
            for profile, enabled in profiles.items():
                toggle = Adw.SwitchRow(title=mode_titles[profile], active=enabled)
                toggle.connect('notify::active', lambda widget, _, d=device['id'], p=profile:
                    apply('headset_profile', {'id': d, 'profile': p, 'enabled': widget.get_active()}))
                row.add_row(toggle)
            if controls and device.get('link_control'):
                action = 'bluetooth_disconnect' if connected is True else 'bluetooth_connect'
                title = 'Disconnect' if connected is True else 'Pair and connect' if paired is False else 'Connect'
                button = Gtk.Button(label=title, valign=Gtk.Align.CENTER)
                button.connect('clicked', lambda _, a=action, d=device['id']: apply(a, {'id': d}))
                row.add_suffix(button)
                if isinstance(row, Adw.ActionRow):
                    row.set_activatable_widget(button)
            elif legacy and device['kind'] == 'audio' and device['transport'] == 'bluetooth':
                button = Gtk.Button(label='Open on phone', valign=Gtk.Align.CENTER)
                button.connect('clicked', lambda _, d=device['id']: apply('headset_settings', {'id': d}))
                row.add_suffix(button)
                row.set_activatable_widget(button)
            row.set_sensitive(not busy)
            row.set_title_lines(2)
            row.set_subtitle_lines(3)
            row.add_prefix(Gtk.Image(icon_name=icon))
            group.add(row)

    def error(self, message):
        if self.get_application().keep_in_background(self) and not self.get_visible():
            self.present()
        self.access_check_pending = False
        if 'NotAuthorized' in message:
            self.authorized = False
            self.render({})
            self.render_firefox('{}')
            self.render_notification_code_copy(None)
            self.show_access_prompt()
            return
        if 'ServiceUnknown' in message or 'NameHasNoOwner' in message:
            message = 'Unity daemon is stopped. Start unityd with systemctl --user start unityd.'
        if any(s in message for s in ('NotAuthorized', 'daemon stopped', 'daemon is stopped', 'Disconnected')):
            self.authorized = False
            self.render({})
            self.render_firefox('{}')
            self.render_notification_code_copy(None)
        self.banner.set_title(message)
        self.banner.set_button_label('Retry')
        self.banner.set_revealed(True)

    def show_access_prompt(self):
        self.access_row.set_subtitle('Allow Unity to show phone data and Firefox page summaries, and control supported features.')
        self.access_button.set_visible(True)
        self.access_button.set_sensitive(bool(self.bus_name))
        self.banner.set_title('Allow Unity to access your devices and browser.')
        self.banner.set_button_label('Allow access')
        self.banner.set_revealed(True)

    def banner_action(self, *_):
        if self.banner.get_button_label() == 'Allow access' and self.bus_name and not self.authorized:
            self.authorize_this_app()
        else:
            self.refresh()

    def authorize_this_app(self, *_):
        if not self.bus_name or self.authorized:
            return
        dialog = Adw.AlertDialog(heading='Allow Unity access?',
            body='Unity can display phone notifications, files and Firefox page summaries, and use controls such as playing media and restoring Firefox pages. Access applies to this app session.')
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('allow', 'Allow access')
        dialog.set_response_appearance('allow', Adw.ResponseAppearance.SUGGESTED)
        name = self.bus_name
        def respond(dialog, response):
            if response != 'allow' or name != self.bus_name:
                return
            installed = Path(__file__).resolve().parents[2] / 'libexec/unity/unityctl'
            helper = str(installed) if installed.is_file() else shutil.which('unityctl')
            if not helper:
                self.access_row.set_subtitle(f'Install unityctl or run: unityctl authorize {name}')
                return
            self.access_button.set_sensitive(False)
            try:
                process = Gio.Subprocess.new([helper, 'authorize', name], Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_PIPE)
                def finished(process, result):
                    try:
                        process.communicate_utf8_finish(result)
                        if not process.get_successful():
                            raise RuntimeError('Approval failed. Check that unityctl and unityd are installed together.')
                        self.refresh()
                    except (GLib.Error, RuntimeError) as e:
                        self.access_row.set_subtitle(str(e))
                        self.access_button.set_sensitive(True)
                process.communicate_utf8_async(None, None, finished)
            except GLib.Error as e:
                self.access_row.set_subtitle(e.message)
                self.access_button.set_sensitive(True)
        dialog.connect('response', respond)
        dialog.present(self)

    def changed(self, path):
        if path.startswith('screen-frame:'):
            if path.removeprefix('screen-frame:') == self.path:
                self.fetch_screen_frame()
            return
        if path == 'daemon-restarted':
            self.requested_access = self.authorized = False
            self.access_check_pending = False
            self.bus_name = None
            self.operations.clear()
            self.render({})
            self.render_firefox('{}')
            self.render_notification_code_copy(None)
            path = ROOT
        if path == ROOT and self.pairing_active and self.authorized:
            self.client.manager('PairingInfo', done=self.pairing)
        if path == ROOT:
            self.fetch_notification_code_copy()
        if path in self.operations:
            self.client.call(path, 'org.unityconnect.Operation1', 'GetState', done=lambda s: self.operation(path, json.loads(s)),
                             failed=lambda message: self.operation_error(path, message))
        if '/operations/' in path:
            return
        if not self.pending_refresh:
            self.pending_refresh = True
            GLib.idle_add(self.refresh)

    def refresh(self):
        if self.access_check_pending:
            return False
        self.pending_refresh = False
        self.access_check_pending = True
        if not self.requested_access:
            self.requested_access = True
            self.client.manager('RequestAccess', '(sas)', ('Unity GTK', ['read', 'control']), self.access_requested)
        else:
            self.client.manager('GetAccessStatus', done=self.access_status)
        return False

    def access_requested(self, name):
        self.bus_name = name
        self.client.manager('GetAccessStatus', done=self.access_status)

    def access_status(self, payload):
        self.access_check_pending = False
        status = json.loads(payload)
        approved = status.get('approved') and all(s in status.get('scopes', []) for s in ('read', 'control'))
        if self.authorized and not approved:
            self.authorized = False
            self.render({})
        self.authorized = bool(approved)
        if self.authorized:
            self.fetch_firefox()
            if self.notification_code_copy is None:
                self.fetch_notification_code_copy()
        else:
            self.render_firefox('{}')
            self.render_notification_code_copy(None)
        self.access_button.set_visible(not self.authorized)
        if self.authorized:
            self.access_row.set_subtitle('Unity has access for this app session.')
            self.banner.set_button_label('Retry')
            self.banner.set_revealed(False)
        else:
            self.show_access_prompt()
        self.render_capabilities()
        self.client.manager('ListDevices', done=self.listed)
        # Approval can arrive while GetAccessStatus is in flight. Preserve the
        # signal-triggered refresh so an earlier unapproved snapshot cannot win.
        if self.pending_refresh:
            GLib.idle_add(self.refresh)

    def listed(self, paths):
        self.properties_revision += 1
        revision = self.properties_revision
        self.devices = {p: self.devices.get(p, {}) for p in paths}
        if self.popup_device:
            target = '/org/unityconnect/devices/d_' + self.popup_device
            if target in paths:
                if self.path != target:
                    self.generation += 1
                    self.render({})
                self.path = target
                self.popup_device = None
        if not paths:
            self.path = None
            self.capabilities = {}
            self.updating_dropdown = True
            self.device_dropdown.set_model(Gtk.StringList.new(['No paired devices']))
            self.updating_dropdown = False
            self.render({})
            self.banner.set_title('No paired devices. Open Settings to pair a phone.')
            self.banner.set_revealed(True)
            return
        for path in paths:
            self.client.call(path, 'org.freedesktop.DBus.Properties', 'GetAll', '(s)', ('org.unityconnect.Device1',),
                lambda props, p=path: self.properties(p, props) if revision == self.properties_revision else None)

    def properties(self, path, props):
        if path not in self.devices:
            return
        self.devices[path] = {k: v.unpack() if isinstance(v, GLib.Variant) else v for k, v in props.items()}
        paths = list(self.devices)
        if self.path not in paths:
            self.path = paths[0]
        self.updating_dropdown = True
        self.device_dropdown.set_model(Gtk.StringList.new([self.devices[p].get('Name', 'Loading…') for p in paths]))
        self.device_dropdown.set_selected(paths.index(self.path))
        self.updating_dropdown = False
        if path == self.path:
            self.capabilities = {c['id']: c for c in json.loads(props.get('CapabilitiesJson', '[]'))}
            if not props.get('Connected'):
                self.render({})
            elif self.authorized:
                generation = self.generation
                self.state_request_revision += 1
                revision = self.state_request_revision
                self.client.call(path, 'org.unityconnect.Device1', 'GetState', done=lambda s:
                    self.render(json.loads(s)) if self.path == path and generation == self.generation
                    and revision == self.state_request_revision
                    and self.authorized and self.devices.get(path, {}).get('Connected') else None)
            self.render_capabilities()
            if self.open_page and self.open_page[0] == path:
                self.nav.select_row(self.pages[self.open_page[1]])
                self.open_page = None

    def device_selected(self, dropdown, _):
        if self.updating_dropdown:
            return
        paths = list(self.devices)
        index = dropdown.get_selected()
        if index < len(paths) and paths[index] != self.path:
            self.path = paths[index]
            self.capabilities = {}
            self.phone_media_output_pending = False
            self.render({})
            self.refresh()

    def enabled(self, feature):
        return bool(self.authorized and self.path and self.devices.get(self.path, {}).get('Connected') and
                    self.capabilities.get(feature, {}).get('status') in ('available', 'user_action_required'))

    def render_capabilities(self):
        signature = json.dumps([self.authorized, self.capabilities], sort_keys=True)
        if signature != self.cap_signature:
            self.cap_signature = signature
            for row in self.cap_rows:
                self.cap_group.remove(row)
            self.cap_rows.clear()
            for feature, cap in self.capabilities.items():
                if feature in ('call_control', 'call_notifications'): continue
                title = {'sms': 'Unity Messages bridge', 'audio': 'Phone and laptop audio',
                    'peripherals': 'Connected devices'}.get(feature, feature.replace('_', ' ').title())
                row = Adw.SwitchRow(title=title, subtitle=cap['reason'] or cap['status'].replace('_', ' '))
                row.set_subtitle_lines(3)
                row.set_active(cap['status'] != 'disabled')
                row.set_sensitive(self.authorized and cap['status'] in ('available', 'disabled', 'user_action_required'))
                row.connect('notify::active', lambda row, _, f=feature: self.client.call(self.path,
                    'org.unityconnect.Device1', 'SetFeatureEnabled', '(sb)', (f, row.get_active())))
                self.cap_group.add(row)
                self.cap_rows.append(row)
        controls = [(self.find_button, 'find'), (self.url_button, 'urls'),
                    (self.browse_button, 'browsing'), (self.remote_button, 'remote_input'),
                    (self.unlock_phone_button, 'unlock'), (self.unlock_setup_button, 'unlock'), (self.scrcpy_start, 'scrcpy'), (self.lock_phone_button, 'lock'), (self.share_desktop_button, 'screen'), (self.view_phone_button, 'screen'),
                    (self.pad, 'remote_input'), (self.ringer_button, 'ringer'), (self.hotspot_button, 'hotspot')]
        for widget, feature in controls:
            widget.set_sensitive(self.enabled(feature))
        self.routines_group.set_visible(self.capabilities.get('samsung_routines', {}).get('status') in
                                        ('available', 'disabled', 'permission_required', 'user_action_required'))
        for button in self.routine_buttons:
            button.set_sensitive(self.enabled('samsung_routines'))
        self.render_phone_connectivity(self.phone_connectivity_state)
        self.render_peripherals()
        self.discovery_button.set_sensitive(self.authorized)
        self.unpair_button.set_sensitive(bool(self.authorized and self.path))
        groups = {'notifications': ['notifications'],
                  'files': ['files', 'browsing'], 'media': ['media', 'desktop_media', 'sound', 'audio', 'camera', 'microphone', 'ringer'],
                  'remote': ['remote_input', 'find', 'lock', 'unlock', 'screen', 'scrcpy']}
        for page, features in groups.items():
            visible = any(self.capabilities.get(f, {}).get('status') in ('available', 'user_action_required') for f in features)
            if page == 'media' and any(f in self.capabilities for f in ('audio', 'camera', 'microphone')):
                visible = True
            if page == 'files':
                visible = True
            self.pages[page].set_visible(visible)
            if not visible and self.stack.get_visible_child_name() == page:
                self.nav.select_row(self.pages['overview'])
        self.update_media_controls()
        self.render_sound(self.sound_state)
        self.render_phone_inputs(self.input_state)
        self.render_audio_route(self.audio_state)
        self.render_screen(self.screen_state)
        self.render_scrcpy(self.scrcpy_state)
        if self.enabled('apps'):
            self.load_apps()
        self.render_file_selection()
        self.get_application().update_desktop()

    @staticmethod
    def clear(box):
        while box.get_first_child():
            box.remove(box.get_first_child())

    def render(self, device):
        state = device.get('state', {})
        connected = device.get('connected', False)
        self.device_heading.set_label(device.get('name') or 'Your phone, at a glance')
        transport = state.get('transport', {})
        self.connection_value.set_label({'both': 'LAN + Bluetooth connected', 'bluetooth': 'Bluetooth connected',
            'lan': 'LAN connected'}.get(transport.get('kind'), 'Connected') if connected else 'Disconnected')
        self.render_battery(state.get('battery', {}) if connected else {})
        self.render_find_phone(state.get('find', {}) if connected else {})
        self.render_media_sources(state if connected else {})
        self.render_sound(state if connected else {})
        self.ringer_state = state.get('ringer', {}) if connected and self.authorized else {}
        self.render_phone_connectivity(state.get('phone_connectivity', {}) if connected and self.authorized else {})
        self.phone_peripherals = state.get('peripherals', {}) if connected and self.authorized else {}
        self.laptop_bluetooth_allowed = bool(connected and self.authorized and device.get('bluetooth_control'))
        if not connected:
            self.audio_pending = False
        self.render_phone_inputs(state if connected else {})
        self.render_audio_route(state.get('audio', {}))
        self.render_screen(state.get('screen', {}))
        self.render_scrcpy(state.get('scrcpy', {}))
        self.clip_receive.set_label(state.get('clipboard', {}).get('text', ''))
        self.clip_receive.set_visible(bool(self.clip_receive.get_label()))
        self.incoming_url = state.get('urls', {}).get('url')
        self.url_receive.set_subtitle(self.incoming_url or 'No shared URL')
        self.url_open.set_sensitive(bool(self.incoming_url))
        previous_received_path = self.received_path
        self.received_path = state.get('files', {}).get('received_path')
        self.file_open.set_visible(bool(self.received_path))
        if self.received_path and self.received_path != previous_received_path and not self.file_sending:
            self.file_status.set_title('File received')
            self.file_status.set_subtitle(self.received_path.rsplit('/', 1)[-1])
        self.render_notifications(state.get('notifications', {}))
        if not connected:
            self.generation += 1
            self.render_apps()
            if self.file_sending:
                self.file_send_token += 1
                self.file_sending = False
                self.file_send_error = 'Transfer interrupted. Reconnect and send the remaining files again.'
                self.file_status.set_title('Transfer interrupted')
            self.clear(self.browser)
        else:
            self.banner.set_revealed(False)
            self.access_row.set_subtitle('Unity has access for this app session.')
        self.render_capabilities()
        self.clip_status.set_subtitle('Text syncs automatically in both directions. For Android background sending, allow Shizuku access in Unity on your phone; keep your current keyboard.'
            if connected and self.enabled('clipboard') else 'Connect and enable Clipboard to sync text automatically.')
        if connected and hasattr(self, 'client'):
            self.load_visible()

    def render_phone_connectivity(self, state):
        reporting = self.enabled('phone_connectivity')
        if state != self.phone_connectivity_state:
            self.connectivity_notice = ''
        self.phone_connectivity_state = state if reporting else {}
        state = self.phone_connectivity_state
        if not reporting or not state:
            self.hotspot_command_pending = False
            self.bluetooth_commands_pending.clear()
            self.connectivity_notice = ''
        self.connectivity_updating = True
        hotspot = state.get('hotspot_enabled')
        self.phone_hotspot.set_active(hotspot is True)
        self.phone_hotspot.set_sensitive(reporting and self.enabled('samsung_routines') and
                                      isinstance(hotspot, bool) and not self.hotspot_command_pending)
        self.phone_hotspot.set_subtitle(('On' if hotspot else 'Off') + ' · Reported by phone' if isinstance(hotspot, bool) else
            'Hotspot state unavailable · use the On and Off buttons below')
        self.hotspot_choices.set_visible(not isinstance(hotspot, bool))
        for button in (self.hotspot_on_button, self.hotspot_off_button):
            button.set_sensitive(self.enabled('samsung_routines') and not self.hotspot_command_pending)
        self.connectivity_refresh.set_sensitive(reporting)
        devices = {device['address']: device for device in state.get('devices', [])}
        for address in list(self.phone_device_rows):
            if address not in devices:
                self.phone_bluetooth_group.remove(self.phone_device_rows.pop(address))
                self.bluetooth_commands_pending.discard(address)
        for address, device in devices.items():
            row = self.phone_device_rows.get(address)
            if row is None:
                row = Adw.SwitchRow()
                row.set_use_markup(False); row.set_subtitle_lines(3); row.set_title_lines(2)
                row.connect('notify::active', lambda row, _, target=address: self.toggle_phone_bluetooth(row, target))
                self.phone_device_rows[address] = row
                self.phone_bluetooth_group.add(row)
            row.set_title(device.get('name') or 'Bluetooth device')
            row.set_subtitle(address + ' · ' + ', '.join(device.get('profiles', [])) +
                             (' · Disconnect trigger pending' if address in self.bluetooth_commands_pending else ' · Connected'))
            row.set_tooltip_text('Samsung routine keyword: UNITY_BLUETOOTH_DISCONNECT_' + address.replace(':', ''))
            row.set_active(True)
            row.set_sensitive(reporting and self.enabled('samsung_routines') and address not in self.bluetooth_commands_pending)
        self.phone_bluetooth_hint.set_visible(not devices)
        status = state.get('bluetooth_status')
        self.phone_bluetooth_hint.set_title({'permission_required': 'Allow Nearby devices on your phone', 'off': 'Phone Bluetooth is off',
            'unsupported': 'Phone Bluetooth is unavailable'}.get(status, 'No connected Bluetooth devices reported' if state else 'No phone connection report'))
        self.phone_bluetooth_hint.set_subtitle(state.get('reason') or 'Enable Phone connectivity and allow Nearby devices in Unity on your phone.')
        self.connectivity_status.set_label(self.connectivity_notice or state.get('reason', ''))
        self.connectivity_updating = False
        self.get_application().update_desktop()

    def toggle_phone_hotspot(self, row, _):
        if self.connectivity_updating:
            return
        desired = row.get_active()
        if not isinstance(self.phone_connectivity_state.get('hotspot_enabled'), bool) or desired == self.phone_connectivity_state['hotspot_enabled']:
            return
        self.request_phone_hotspot(desired)

    def request_phone_hotspot(self, desired):
        if not self.enabled('samsung_routines'):
            self.render_phone_connectivity(self.phone_connectivity_state)
            return
        self.hotspot_command_pending = True
        self.connectivity_notice = 'Sending Mobile Hotspot trigger…'
        self.render_phone_connectivity(self.phone_connectivity_state)
        def finished(result):
            self.hotspot_command_pending = False
            self.connectivity_notice = result.get('reason', 'Hotspot trigger sent; waiting for the phone state.') if result else 'Hotspot trigger failed. Check phone permissions and routines.'
            self.render_phone_connectivity(self.phone_connectivity_state)
        self.execute('samsung_routines', 'hotspot_on' if desired else 'hotspot_off', done=finished)

    def toggle_phone_bluetooth(self, row, address):
        if self.connectivity_updating or row.get_active():
            return
        self.request_bluetooth_disconnect(address)

    def request_bluetooth_disconnect(self, address):
        if address not in self.phone_device_rows or not self.enabled('samsung_routines'):
            self.render_phone_connectivity(self.phone_connectivity_state)
            return
        self.bluetooth_commands_pending.add(address)
        self.connectivity_notice = 'Sending Bluetooth disconnect trigger…'
        self.render_phone_connectivity(self.phone_connectivity_state)
        def finished(result):
            self.bluetooth_commands_pending.discard(address)
            self.connectivity_notice = result.get('reason', 'Disconnect trigger sent; waiting for the phone state.') if result else 'Disconnect trigger failed. Check the device-specific phone routine.'
            self.render_phone_connectivity(self.phone_connectivity_state)
        self.execute('samsung_routines', 'disconnect_bluetooth_device', {'address': address}, done=finished)

    def render_battery(self, battery):
        self.battery_value.set_label(f"{battery['level']}%" if battery else 'Unavailable')
        self.battery_power.set_visible(bool(battery))
        if not battery:
            self.battery_power.set_label('')
            return
        watts = battery.get('power_w')
        valid_power = isinstance(watts, (int, float)) and not isinstance(watts, bool) and math.isfinite(watts)
        self.battery_power.set_label(f'{"Charging" if watts < 0 else "Power draw"} · {abs(watts):.2f} W' if valid_power else 'Power draw unavailable')

    def render_notifications(self, notifications):
        if notifications == self.last_notifications:
            return
        self.last_notifications = notifications
        for key in list(self.notification_cards):
            if key not in notifications or self.notification_cards[key][0] != notifications[key]:
                self.notifications.remove(self.notification_cards.pop(key)[1])
        self.notification_count.set_label(f"Notifications · {len(notifications)}" if notifications else 'Notifications')
        self.notifications_empty.set_visible(not notifications)
        previous = None
        for key, item in sorted(notifications.items(), key=lambda pair: pair[1].get('timestamp', 0), reverse=True):
            if key in self.notification_cards:
                card = self.notification_cards[key][1]
                self.notifications.reorder_child_after(card, previous)
                previous = card
                continue
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            card.add_css_class('unity-card')
            card.add_css_class('notification-card')
            header = Gtk.Box(spacing=10)
            header.append(Gtk.Image(icon_name='application-x-executable-symbolic'))
            app = item.get('app_name') or item.get('app', '').rsplit('.', 1)[-1]
            header.append(label(app, 'heading', hexpand=True, ellipsize=Pango.EllipsizeMode.END))
            header.append(label(timestamp(item.get('timestamp')), 'dim-label'))
            dismiss = icon_button('window-close-symbolic', 'Dismiss notification', lambda _, k=key: self.execute('notifications', 'dismiss', {'id': k}), 'flat')
            dismiss.set_sensitive(self.enabled('notifications'))
            header.append(dismiss)
            card.append(header)
            if item.get('title'):
                card.append(label(item['title'], 'heading', wrap=True, selectable=True))
            if item.get('text'):
                text = label(item['text'], wrap=True, selectable=True)
                text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                card.append(text)
            actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=8, row_spacing=8, max_children_per_line=4, homogeneous=False)
            for action in item.get('actions', []):
                row = Gtk.Box(spacing=8)
                reply = Gtk.Entry(placeholder_text='Write a reply…', hexpand=True) if action.get('reply') else None
                if reply:
                    row.append(reply)
                button = Gtk.Button(label=action.get('title') or 'Action')
                button.connect('clicked', lambda _, k=key, a=action, e=reply: self.execute('notification_actions',
                    'reply' if e else 'invoke', {'id': k, 'action': a['id'], **({'text': e.get_text()} if e else {})}))
                button.set_sensitive(self.enabled('notification_actions'))
                row.append(button)
                actions.insert(row, -1)
            if item.get('actions'):
                card.append(actions)
            self.notifications.append(card)
            self.notification_cards[key] = (item, card)
            self.notifications.reorder_child_after(card, previous)
            previous = card

    def execute(self, feature, action, data=None, done=None, quiet=False):
        if not self.path or not self.enabled(feature):
            if done:
                done(None)
            elif not quiet:
                self.error('This feature is currently unavailable.')
            return
        meta = {'feature': feature, 'action': action, 'device': self.path, 'generation': self.generation, 'done': done, 'quiet': quiet}
        def failed(message):
            if meta['generation'] != self.generation:
                return
            if done:
                done(None)
            if not quiet:
                self.error(message)
        self.client.call(self.path, 'org.unityconnect.Device1', 'Execute', '(sss)',
            (feature, action, json.dumps(data or {})), lambda path: self.started(path, meta), failed=failed)

    def started(self, path, meta):
        if meta['generation'] != self.generation:
            return
        self.operations[path] = meta
        if not meta['quiet']:
            self.activity_row.set_title(f"{meta['feature'].replace('_', ' ').title()} in progress")
        self.client.call(path, 'org.unityconnect.Operation1', 'GetState', done=lambda s: self.operation(path, json.loads(s)),
                         failed=lambda message: self.operation_error(path, message))

    def operation_error(self, path, message):
        meta = self.operations.pop(path, None)
        if not meta or meta['device'] != self.path or meta['generation'] != self.generation:
            return
        if meta['done']:
            meta['done'](None)
        if not meta['quiet']:
            self.error(message)

    def operation(self, path, op):
        meta = self.operations.get(path)
        if not meta:
            return
        if meta['device'] != self.path or meta['generation'] != self.generation:
            self.operations.pop(path, None)
            return
        if not meta['quiet']:
            self.activity_row.set_title(f"{op['feature'].replace('_', ' ').title()}: {op['status']}")
            self.activity_row.set_subtitle(op.get('error') or f"Progress: {op['progress']}%")
        if op['status'] == 'running':
            if op['feature'] == 'files':
                self.file_status.set_title(f"Sending · {op['progress']}%")
            return
        if op['feature'] == 'files':
            self.file_status.set_title('File sent' if op['status'] == 'completed' else 'Transfer failed')
            self.file_status.set_subtitle(op.get('error') or (op.get('result') or {}).get('name', ''))
        self.operations.pop(path, None)
        result = op.get('result') or {}
        if meta['done']:
            meta['done'](result if op['status'] == 'completed' else None)
        if op['status'] != 'completed':
            if not meta['quiet']:
                self.error(op.get('error') or 'Operation failed')
        elif not meta['quiet']:
            self.toasts.add_toast(Adw.Toast(title=result.get('reason', 'Operation completed')
                                          if op['feature'] in ('samsung_routines', 'peripherals') else 'Operation completed'))

    def open_gallery(self, *_):
        executable = shutil.which('unity-gallery')
        source = Path(__file__).resolve().parents[2] / 'Unity_Gallery/run.sh'
        argv = [executable] if executable else [str(source)] if source.is_file() else None
        if not argv:
            self.error('Install Unity Gallery with: python3 scripts/install.py --component gallery')
            return
        if self.path and self.path in self.devices:
            device_id = self.devices[self.path].get('Id')
            if device_id:
                argv += ['--device', device_id]
        try:
            Gio.Subprocess.new(argv, Gio.SubprocessFlags.NONE)
        except GLib.Error as error:
            self.error(str(error))

    def show_browser(self, result):
        if result is None:
            return
        self.clear(self.browser)
        for item in result.get('entries', []):
            row = Adw.ActionRow(title=item.get('name', ''), subtitle='Folder' if item.get('directory') else size_text(item.get('size')))
            row.set_title_lines(2)
            row.add_prefix(Gtk.Image(icon_name='folder-symbolic' if item.get('directory') else 'text-x-generic-symbolic'))
            button = icon_button('go-next-symbolic' if item.get('directory') else 'folder-download-symbolic',
                'Open folder' if item.get('directory') else 'Download file', lambda _, i=item: self.execute('browsing',
                    'list' if i.get('directory') else 'get', {'id': i['id']}, done=self.show_browser if i.get('directory') else None), 'flat')
            row.add_suffix(button)
            row.set_activatable_widget(button)
            self.browser.append(row)

    @staticmethod
    def playback_time(ms):
        seconds = max(0, int(ms or 0)) // 1000
        return f'{seconds // 60}:{seconds % 60:02}'

    def render_sound(self, state):
        self.sound_state = state
        for source, widgets in self.sound_widgets.items():
            sound = state.get('desktop_sound' if source == 'desktop' else 'sound', {})
            allowed = bool(self.enabled('sound') and sound.get('available') and sound.get('origin') == source)
            pending = self.sound_pending.get(source)
            target = (self.path, self.generation, sound.get('output'))
            if pending and (not allowed or pending['target'] != target):
                GLib.source_remove(pending['timer'])
                self.sound_pending.pop(source, None)
                pending = None
            widgets['scale'].set_sensitive(allowed)
            widgets['mute'].set_sensitive(allowed)
            if not pending: widgets['scale'].set_value(sound.get('volume', 0))
            widgets['level'].set_label(('>100%' if sound.get('boosted') else str(sound.get('volume', 0)) + '%') if sound else 'Unavailable')
            widgets['hint'].set_label(sound.get('error') or sound.get('name') or 'Connect and enable Media and sound controls on your phone.')
            widgets['mute'].set_icon_name('audio-volume-muted-symbolic' if sound.get('muted') else 'audio-volume-high-symbolic')
            widgets['mute'].set_tooltip_text(('Unmute' if sound.get('muted') else 'Mute') + (' laptop' if source == 'desktop' else ' phone'))
        self.render_phone_media_output(state)
        self.get_application().update_desktop()

    def render_phone_media_output(self, state):
        if not self.enabled('sound'): self.phone_media_output_pending = False
        output = state.get('sound',{}).get('media_output',{})
        routes = output.get('routes',[])
        signature = tuple((r['id'],r.get('name'),r.get('selected')) for r in routes)
        if signature != self.phone_media_output_signature:
            self.phone_media_output_signature = signature
            self.phone_media_output_options = [r['id'] for r in routes]
            self.phone_media_output.set_model(Gtk.StringList.new([r.get('name') or 'Audio output' for r in routes] or ['No media outputs available']))
            self.phone_media_output.set_selected(next((i for i,r in enumerate(routes) if r.get('selected')),0))
        ready = bool(self.enabled('sound') and output.get('available') and routes and not self.phone_media_output_pending)
        self.phone_media_output.set_sensitive(ready)
        self.phone_media_output_apply.set_sensitive(ready)
        self.phone_media_output.set_subtitle(output.get('error') or ('Phone speaker, wired and Bluetooth media devices' if routes else 'Update Unity on your phone and allow its Shizuku access.'))
        self.phone_media_output.set_subtitle_lines(3)

    def select_phone_media_output(self, *_):
        index = self.phone_media_output.get_selected()
        if not self.phone_media_output.get_sensitive() or index>=len(self.phone_media_output_options): return
        target = (self.path,self.generation)
        choice = self.phone_media_output_options[index]
        self.phone_media_output_pending = True
        self.render_phone_media_output(self.sound_state)
        def finished(_):
            if target != (self.path,self.generation): return
            self.phone_media_output_pending = False
            self.render_phone_media_output(self.sound_state)
        self.execute('sound','media_output',{'source':'phone','output':choice},done=finished)

    def change_sound(self, scale, scroll, value, source):
        if not scale.get_sensitive(): return True
        sound = self.sound_state.get('desktop_sound' if source == 'desktop' else 'sound', {})
        target = (self.path, self.generation, sound.get('output'))
        old = self.sound_pending.pop(source, None)
        if old: GLib.source_remove(old['timer'])
        percent = int(round(max(0, min(100, value))))
        self.sound_widgets[source]['level'].set_label(str(percent) + '%')
        def submit():
            pending = self.sound_pending.pop(source, None)
            current = self.sound_state.get('desktop_sound' if source == 'desktop' else 'sound', {})
            if pending and pending['target'] == (self.path, self.generation, current.get('output')):
                payload = {'source': source, 'volume': percent}
                if source == 'desktop': payload['output'] = current.get('output', '')
                self.execute('sound', 'volume', payload, quiet=True)
            return False
        timer = GLib.timeout_add(160, submit)
        self.sound_pending[source] = {'timer': timer, 'target': target}
        return False

    def mute_sound(self, source):
        pending = self.sound_pending.pop(source, None)
        if pending: GLib.source_remove(pending['timer'])
        sound = self.sound_state.get('desktop_sound' if source == 'desktop' else 'sound', {})
        if not self.enabled('sound') or not sound.get('available'): return
        payload = {'source': source, 'muted': not sound.get('muted', False)}
        if source == 'desktop': payload['output'] = sound.get('output', '')
        self.execute('sound', 'mute', payload, quiet=True)

    def render_media_sources(self, state):
        phone = state.get('media', {})
        phones = phone.get('players') if 'players' in phone else ([phone] if phone.get('active', bool(phone.get('title'))) else [])
        players = [dict(p, origin='phone') for p in (phones or []) if p.get('origin', 'phone') == 'phone']
        players += [dict(p) for p in state.get('desktop_media', {}).get('players', []) if p.get('origin') == 'desktop']
        self.media_players = players
        key = lambda p: (p.get('origin'), p.get('session', ''))
        selected = next((p for p in players if key(p) == self.media_selection), None)
        if selected is None:
            selected = next((p for p in players if p.get('playing')), players[0] if players else {})
        self.media_selection = key(selected) if selected else None
        signature = [(key(p), p.get('app_name') or p.get('package')) for p in players]
        self.media_picker_updating = True
        if signature != self.media_model_signature:
            names = [('Laptop' if p.get('origin') == 'desktop' else 'Phone') + ' · ' + (p.get('app_name') or p.get('package') or 'Media player') for p in players]
            self.media_picker.set_model(Gtk.StringList.new(names or ['No active players']))
            self.media_model_signature = signature
        if selected: self.media_picker.set_selected(next(i for i,p in enumerate(players) if key(p) == self.media_selection))
        self.media_picker.set_sensitive(bool(players))
        self.media_picker_updating = False
        self.render_media(selected)

    def select_media_player(self, *_):
        if self.media_picker_updating: return
        index = self.media_picker.get_selected()
        if index < len(self.media_players):
            player = self.media_players[index]
            self.media_selection = (player.get('origin'), player.get('session', ''))
            self.render_media(player)

    def media_action(self, action, data=None, quiet=False):
        player = self.media_state
        payload = dict(data or {})
        if player.get('session'): payload['session'] = player['session']
        if action == 'seek' and player.get('origin') == 'desktop': payload['track_id'] = player.get('track_id', '')
        feature = 'desktop_media' if player.get('origin') == 'desktop' else 'media'
        self.execute(feature, action, payload, quiet=quiet)

    @staticmethod
    def media_track_key(media):
        return (media.get('origin'), media.get('session'), media.get('track_id') or
                (media.get('title'), media.get('artist'), media.get('album')))

    def start_media_clock(self):
        if self.media_tick_source is None:
            self.media_tick_source = GLib.timeout_add(250, self.tick_media)

    def stop_media_clock(self):
        if self.media_tick_source is not None:
            GLib.source_remove(self.media_tick_source)
            self.media_tick_source = None

    def tick_media(self):
        media = self.media_state
        duration = max(0, media.get('duration', 0))
        advanced = (time.monotonic() - self.media_sample_at) * 1000 * max(0, min(4, media.get('speed', 1))) if media.get('playing') else 0
        position = max(0, media.get('position', 0) + advanced)
        if duration: position = min(position, duration)
        if not self.pending_seek:
            self.media_seek.set_value(position)
            self.media_elapsed.set_label(self.playback_time(position))
        if self.media_waiting.get_visible(): self.media_waiting.pulse()
        return GLib.SOURCE_CONTINUE

    def render_media(self, media):
        old = self.media_state
        media = dict(media)
        same_track = bool(media and old and self.media_track_key(old) == self.media_track_key(media))
        if same_track and not media.get('duration') and old.get('duration'):
            media['duration'] = old['duration']
        if same_track and not media.get('artwork') and old.get('artwork'):
            media['artwork'] = old['artwork']
        if self.pending_seek and (not media or (old.get('origin'), old.get('session'), old.get('track_id')) != (media.get('origin'), media.get('session'), media.get('track_id'))):
            GLib.source_remove(self.pending_seek)
            self.pending_seek = None
        self.media_state = media
        self.media_sample_at = time.monotonic()
        self.media_title.set_label(media.get('title') or 'Nothing playing')
        self.media_artist.set_label(media.get('artist') or ('Unknown artist' if media.get('title') else 'Start playback on your laptop or phone.'))
        self.media_album.set_label(media.get('album', ''))
        self.media_album.set_visible(bool(media.get('album')))
        self.media_source.set_label(('Laptop' if media.get('origin') == 'desktop' else 'Phone') + ' · ' + (media.get('app_name') or media.get('package') or 'Media'))
        artwork = media.get('artwork')
        art_key = artwork.get('data') if artwork else None
        if art_key != self.art_key:
            self.art_key = art_key
            self.art_picture.set_paintable(image_texture(artwork, media=True))
        self.art_stack.set_visible_child_name('image' if self.art_picture.get_paintable() else 'empty')
        duration = media.get('duration', 0)
        position = min(media.get('position', 0), duration) if duration else media.get('position', 0)
        self.media_seek.set_visible(bool(duration))
        self.media_waiting.set_visible(bool(media.get('active', bool(media.get('title'))) and not duration))
        self.media_seek.set_range(0, max(1, duration))
        self.media_seek.set_value(position)
        self.media_elapsed.set_label(self.playback_time(position))
        self.media_duration.set_label(self.playback_time(duration) if duration else '—:—')
        self.media_info.set_label(('Playing' if media.get('playing') else 'Paused') if media.get('title') else 'No active session')
        self.media_toggle.set_icon_name('media-playback-pause-symbolic' if media.get('playing') else 'media-playback-start-symbolic')
        self.media_toggle.set_tooltip_text('Pause' if media.get('playing') else 'Play')
        self.update_media_controls()
        self.get_application().update_desktop()

    def update_media_controls(self):
        media = self.media_state
        active = media.get('active', bool(media.get('title')))
        allowed = media.get('actions')
        for button, action in [(self.media_previous, 'previous'), (self.media_next, 'next'),
                               (self.media_toggle, 'pause' if media.get('playing') else 'play'), (self.media_seek, 'seek')]:
            button.set_sensitive(bool(self.enabled('desktop_media' if media.get('origin') == 'desktop' else 'media') and active and (allowed is None or action in allowed) and
                (action != 'seek' or media.get('duration', 0) > 0)))

    def phone_unlock_result(self, result):
        if result:
            self.activity_row.set_subtitle(result.get('reason') or result.get('state', 'Unlock request finished'))

    def phone_keyring(self, action, value, done):
        if not self.path:
            return
        device = self.path.rsplit('d_', 1)[-1]
        attrs = ['application', 'org.unityconnect.Unity', 'purpose', 'phone-unlock', 'device', device]
        command = ['/usr/bin/secret-tool', action]
        if action == 'store': command.append('--label=Unity phone unlock')
        try:
            process = Gio.Subprocess.new(command + attrs, Gio.SubprocessFlags.STDIN_PIPE |
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE)
            def complete(child, result):
                try:
                    _, output, error = child.communicate_utf8_finish(result)
                    code = child.get_exit_status()
                    done(code, output or '', bool(error))
                except GLib.Error:
                    done(-1, '', True)
            process.communicate_utf8_async(value + '\n' if value is not None else None, None, complete)
        except GLib.Error:
            done(-1, '', True)

    def unlock_phone(self, done=None):
        target = self.path, self.generation
        if (self.unlock_pending and self.unlock_pending[0] == target) or not self.enabled('unlock'):
            if done: done(None)
            return
        pending = (target, object())
        self.unlock_pending = pending
        def finished(result):
            if self.unlock_pending is pending: self.unlock_pending = False
            if target != (self.path, self.generation):
                if done: done(None)
                return
            self.phone_unlock_result(result)
            if done: done(result)
        def loaded(code, text, error):
            if target != (self.path, self.generation): finished(None); return
            if code not in (0, 1) or error:
                self.error('Could not read your desktop keyring. Unlock your login keyring and try again.')
                finished(None)
                return
            credential = text.removesuffix('\n')
            data = {'credential': credential} if code == 0 and credential else {}
            self.execute('unlock', 'unlock', data, done=finished, quiet=done is not None)
        self.phone_keyring('lookup', None, loaded)

    def setup_phone_unlock(self):
        if not self.path: return
        target = self.path, self.generation
        dialog = Adw.AlertDialog(heading='Automatic phone unlock',
            body='Save this phone’s PIN or password in your desktop keyring. This computer can then unlock the phone while your keyring is available. Patterns are not supported.')
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        first = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text='PIN or password', hexpand=True)
        second = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text='Confirm PIN or password', hexpand=True)
        first.set_max_width_chars(32); second.set_max_width_chars(32)
        box.append(first); box.append(second); dialog.set_extra_child(box)
        dialog.add_response('cancel', 'Cancel'); dialog.add_response('forget', 'Forget Saved Credential'); dialog.add_response('save', 'Save')
        dialog.set_response_appearance('save', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel'); dialog.set_close_response('cancel')
        def changed(*_):
            text = first.get_text()
            dialog.set_response_enabled('save', bool(1 <= len(text) <= 128 and text == second.get_text() and all(32 <= ord(c) <= 126 for c in text)))
        first.connect('changed', changed); second.connect('changed', changed); changed()
        def response(_, selected):
            if target != (self.path, self.generation): first.set_text(''); second.set_text(''); return
            value = first.get_text() if selected == 'save' else None
            first.set_text(''); second.set_text('')
            if selected not in ('save', 'forget'): return
            def saved(code, _text, error):
                if target != (self.path, self.generation): return
                if code == 0 or selected == 'forget' and code == 1:
                    self.toasts.add_toast(Adw.Toast(title='Unlock credential saved in your keyring' if selected == 'save' else 'Saved unlock credential removed'))
                else:
                    self.error('Could not update your desktop keyring. Unlock it and try again.')
            self.phone_keyring('store' if selected == 'save' else 'clear', value, saved)
        dialog.connect('response', response); dialog.present(self)

    def load_apps(self, force=False):
        target = self.path, self.generation
        if not self.enabled('apps') or self.apps_request or self.apps_loaded == target and not force:
            return
        request = (target, object())
        self.apps_request = request
        self.apps_notice = ''
        self.render_apps()
        def loaded(result):
            if self.apps_request is not request: return
            self.apps_request = None
            if target != (self.path, self.generation) or not self.enabled('apps'): return
            self.apps_loaded = target
            self.desktop_modes = (result or {}).get('desktop_modes', {})
            self.app_items = [item for item in (result or {}).get('apps', []) if isinstance(item, dict)
                and isinstance(item.get('package'), str) and isinstance(item.get('name'), str)]
            self.clear_app_grid()
            self.app_rows = []
            self.app_icon_revision += 1
            self.app_icon_queue, self.app_icon_cache = [], {}
            self.app_icon_inflight = 0
            for item in self.app_items:
                row = Gtk.FlowBoxChild()
                button = Gtk.Button(tooltip_text=item['name'] + '\n' + item['package'], hexpand=True)
                button.add_css_class('flat')
                button.add_css_class('app-tile')
                button.phone_app_package = item['package']
                tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, width_request=112)
                icon = Gtk.Image(icon_name='application-x-executable-symbolic', pixel_size=64, halign=Gtk.Align.CENTER)
                tile.append(icon)
                name = Gtk.Label(label=item['name'], use_markup=False, wrap=True, lines=2, max_width_chars=14,
                    ellipsize=Pango.EllipsizeMode.END, justify=Gtk.Justification.CENTER, height_request=36)
                tile.append(name)
                button.set_child(tile); row.set_child(button)
                button.connect('clicked', lambda _, package=item['package']: self.start_phone_app(package))
                context = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY, propagation_phase=Gtk.PropagationPhase.CAPTURE)
                context.connect('pressed', self.open_app_context_menu, item)
                row.add_controller(context)
                self.apps_grid.append(row)
                self.app_rows.append((row, button, (item['name'] + ' ' + item['package']).casefold()))
                self.app_icon_queue.append((item['package'], icon, row))
            if result is None: self.apps_notice = 'Could not load phone apps. Refresh to try again.'
            elif result.get('truncated'): self.apps_notice = 'Showing the first apps; the phone app list reached its size limit.'
            self.render_apps()
            self.pump_app_icons()
        self.execute('apps', 'list', done=loaded)

    def clear_app_grid(self):
        if self.app_context_menu is not None:
            self.app_context_menu.popdown()
        self.clear(self.apps_grid)

    def open_app_context_menu(self, gesture, presses, x, y, item):
        if presses != 1 or not self.enabled('apps'):
            return
        target = self.path, self.generation
        try:
            launcher = PhoneAppLauncher(self.path.rsplit('/d_', 1)[-1], item['package'])
            pinned = launcher.is_pinned()
        except (OSError, ValueError) as error:
            self.toasts.add_toast(Adw.Toast(title=f'Could not read app launcher: {error}'))
            return
        if self.app_context_menu is not None:
            self.app_context_menu.popdown()
        popover = Gtk.Popover(has_arrow=False)
        action = Gtk.Button(label='Unpin from laptop apps' if pinned else 'Pin to laptop apps')
        action.add_css_class('flat')
        popover.set_child(action)
        popover.set_parent(gesture.get_widget())
        point = Gdk.Rectangle()
        point.x, point.y, point.width, point.height = int(x), int(y), 1, 1
        popover.set_pointing_to(point)

        def closed(menu):
            if self.app_context_menu is menu:
                self.app_context_menu = None
            menu.unparent()

        def toggle(_):
            popover.popdown()
            if target != (self.path, self.generation) or not self.enabled('apps'):
                return
            try:
                ctl = Path(__file__).resolve().parents[2] / 'libexec/unity/unityctl'
                if not os.access(ctl, os.X_OK):
                    ctl = shutil.which('unityctl') or Path.home() / '.local/libexec/unity/unityctl'
                if not os.access(ctl, os.X_OK):
                    raise OSError('Unity CLI is unavailable')
                launcher.register(item['name'], ctl, pinned=not pinned, icon=launcher.cached_icon())
            except OSError as error:
                self.toasts.add_toast(Adw.Toast(title=f'Could not update app launcher: {error}'))
                return
            message = 'Removed from laptop apps' if pinned else 'Pinned to laptop apps'
            self.toasts.add_toast(Adw.Toast(title=message))

        popover.connect('closed', closed)
        action.connect('clicked', toggle)
        self.app_context_menu = popover
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        popover.popup()

    @staticmethod
    def app_icon_texture(result):
        icon = (result or {}).get('icon')
        if not isinstance(icon, dict) or icon.get('mime') != 'image/png' or icon.get('width') != 64 or icon.get('height') != 64:
            return None
        try:
            data = icon['data']
            if not isinstance(data, str) or len(data) > 32768: return None
            raw = base64.b64decode(data, validate=True)
            if len(raw) > 24576 or raw[:8] != b'\x89PNG\r\n\x1a\n' or raw[12:16] != b'IHDR' or int.from_bytes(raw[16:20], 'big') != 64 or int.from_bytes(raw[20:24], 'big') != 64:
                return None
            return Gdk.Texture.new_from_bytes(GLib.Bytes.new(raw))
        except (KeyError, ValueError, GLib.Error):
            return None

    def pump_app_icons(self):
        if not self.enabled('apps') or self.stack.get_visible_child_name() != 'apps': return
        target, revision = (self.path, self.generation), self.app_icon_revision
        while self.app_icon_inflight < 2 and self.app_icon_queue:
            # Prioritize matching apps when the user searches while icons load.
            index = next((i for i, (_, _, row) in enumerate(self.app_icon_queue) if row.get_visible()), None)
            if index is None: break
            package, icon, _ = self.app_icon_queue.pop(index)
            self.app_icon_inflight += 1
            def loaded(result, package=package, icon=icon):
                if target != (self.path, self.generation) or revision != self.app_icon_revision: return
                self.app_icon_inflight -= 1
                if self.enabled('apps') and result and result.get('package') == package:
                    texture = self.app_icon_texture(result)
                    if texture:
                        self.app_icon_cache[package] = texture
                        self.cache_phone_app(package, result)
                        icon.set_from_paintable(texture)
                self.pump_app_icons()
            self.execute('apps', 'icon', {'package': package}, done=loaded, quiet=True)

    def filter_apps(self):
        query = self.apps_search.get_text().strip().casefold()
        visible = 0
        for row, _, text in self.app_rows:
            match = query in text
            row.set_visible(match)
            visible += int(match)
        self.apps_empty.set_visible(visible == 0)
        self.apps_grid.set_visible(visible > 0)
        self.apps_empty.set_title('No matching apps' if query and self.app_rows else 'Your phone apps')
        self.pump_app_icons()

    def render_apps(self):
        target = self.path, self.generation
        available = self.enabled('apps')
        if self.apps_loaded not in (None, target) or self.apps_request and self.apps_request[0] != target or not available:
            self.apps_loaded = self.apps_request = None
            self.app_items, self.app_rows = [], []
            self.desktop_modes = {}
            self.app_icon_revision += 1
            self.app_icon_queue, self.app_icon_cache = [], {}
            self.app_icon_inflight = 0
            self.apps_notice = ''
            self.clear_app_grid()
        active = self.scrcpy_state.get('state') in ('starting', 'streaming')
        sessions = self.app_sessions()
        app_windows = sessions and all(session.get('app') for session in sessions)
        busy = bool(active or self.mirror_pending)
        app_busy = bool(self.mirror_pending or active and not app_windows or any(session.get('state') == 'starting' for session in sessions))
        open_apps = {session.get('app') for session in sessions}
        self.apps_refresh.set_sensitive(available and not self.apps_request)
        self.apps_screen_off.set_sensitive(not busy)
        self.apps_unlock_setup.set_sensitive(self.enabled('unlock') and not busy)
        self.apps_stop.set_sensitive(self.enabled('scrcpy') and active)
        self.apps_stop.set_label('Close all windows' if len(sessions) > 1 else 'Stop')
        for button in (self.desktop_start, self.desktop_quick):
            button.set_sensitive(available and self.enabled('scrcpy') and not busy)
        samsung = self.desktop_modes.get('samsung_dex', {})
        for button in (self.samsung_desktop_start, self.samsung_desktop_quick):
            button.set_sensitive(available and self.enabled('scrcpy') and bool(samsung.get('available')) and not busy)
        self.samsung_desktop_status.set_label('Samsung DeX: ' + (samsung.get('reason') or 'Connect the phone and refresh apps to detect its secondary-display launcher.'))
        self.apps_search.set_sensitive(available)
        for _, button, _ in self.app_rows:
            button.set_sensitive(available and self.enabled('scrcpy') and not app_busy and getattr(button, 'phone_app_package', None) not in open_apps)
        message = 'Connect your phone, enable Phone apps and allow Unity in Shizuku on Android.'
        if available:
            message = (self.apps_notice or f'{len(self.app_items)} phone apps · Click an app to open its virtual display.')
            if self.apps_request: message = 'Loading phone apps…'
            if not self.enabled('scrcpy'): message = 'Enable Phone screen and control (scrcpy) on Android to open apps.'
            if self.scrcpy_state.get('error'): message = self.scrcpy_state['error']
            if active:
                package = self.scrcpy_state.get('app')
                if self.scrcpy_state.get('desktop'):
                    message = ('Samsung DeX ' if self.scrcpy_state.get('desktop_mode') == 'samsung_dex' else 'Phone desktop ') + ('starting…' if self.scrcpy_state['state'] == 'starting' else 'open. Resize the window to reflow the workspace; launch apps from the desktop.')
                else:
                    message = (f'{package} · Resizable app window ' + ('starting…' if self.scrcpy_state['state'] == 'starting' else 'open. Drag the window edges to reflow the app.')) if package else 'Phone screen sharing is active. Press Stop before opening an app.'
                if app_windows:
                    message = f"{len(sessions)} app window{'s' if len(sessions) != 1 else ''} open · Open another app from the grid. Close a window individually or use the button above to close all."
                if (package or self.scrcpy_state.get('desktop')) and self.scrcpy_state.get('screen_off'): message += ' Phone screen off requested.'
            if self.mirror_pending: message = 'Unlocking phone before opening the display…'
        self.apps_status.set_label(message)
        self.filter_apps()

    def cache_phone_app(self, package, result=None):
        device = (self.path or '').rsplit('/d_', 1)[-1]
        try:
            launcher = PhoneAppLauncher(device, package)
            launcher.cache.mkdir(parents=True, exist_ok=True)
            name = next((item['name'] for item in self.app_items if item['package'] == package), package)
            replace_file(launcher.cache / (package + '.json'), json.dumps({'name': name}).encode())
            if result and self.app_icon_texture(result):
                raw = base64.b64decode(result['icon']['data'], validate=True)
                replace_file(launcher.cache / (package + '.png'), raw)
                if launcher.is_pinned():
                    launcher.register(name, icon=raw)
        except (OSError, KeyError, ValueError):
            pass

    def app_sessions(self):
        active = self.scrcpy_state.get('state') in ('starting', 'streaming')
        return self.scrcpy_state.get('sessions', [self.scrcpy_state] if active else [])

    def start_phone_app(self, package):
        self.cache_phone_app(package)
        target = self.path, self.generation
        def launch(result=None):
            if target != (self.path, self.generation): return
            if result: self.cache_phone_app(package, result)
            self.start_phone_display({'app': package, 'resizable': True})
        if package in self.app_icon_cache: launch()
        else: self.execute('apps', 'icon', {'package': package}, done=launch, quiet=True)

    def start_phone_desktop(self, mode='android'):
        if mode not in ('android', 'samsung_dex'): return
        if mode == 'samsung_dex' and not self.desktop_modes.get(mode, {}).get('available'): return
        self.start_phone_display({'desktop': True, 'desktop_mode': mode, 'resizable': True})

    def start_phone_display(self, options):
        sessions = self.app_sessions()
        if not self.enabled('apps') or not self.enabled('scrcpy') or self.mirror_pending:
            return
        if sessions and (not options.get('app') or any(not session.get('app') for session in sessions) or any(session.get('app') == options.get('app') for session in sessions)):
            return
        target = self.path, self.generation
        options = dict(options, control=True, screen_off=self.apps_screen_off.get_active())
        pending = (target, object())
        self.mirror_pending = pending
        self.apps_notice = ''
        self.render_scrcpy(self.scrcpy_state)
        def begin(result):
            if self.mirror_pending is not pending: return
            self.mirror_pending = False
            if target != (self.path, self.generation) or not self.enabled('apps') or not self.enabled('scrcpy'):
                self.render_apps(); return
            if self.enabled('unlock') and (not result or result.get('state') != 'unlocked'):
                self.apps_notice = 'Phone is still locked. Set up automatic phone unlock or unlock it on the phone, then try again.'
                self.render_scrcpy(self.scrcpy_state)
                return
            previous = list(self.app_sessions())
            self.render_scrcpy(dict(options, state='starting', sessions=previous + [dict(options, state='starting')]))
            def started(result):
                if target == (self.path, self.generation) and result is None:
                    self.apps_notice = 'Could not open this app window. Check the phone connection and Shizuku.'
                    if previous: self.render_scrcpy(dict(previous[0], sessions=previous))
                    else: self.render_scrcpy({'state': 'failed', 'error': self.apps_notice})
            self.execute('scrcpy', 'start', options, done=started)
        if self.enabled('unlock'): self.unlock_phone(done=begin)
        else: begin(None)

    def render_scrcpy(self, state):
        self.scrcpy_state = state
        if self.mirror_pending and self.mirror_pending[0] != (self.path, self.generation): self.mirror_pending = False
        active = state.get('state') in ('starting', 'streaming')
        self.scrcpy_start.set_sensitive(self.enabled('scrcpy') and not active and not self.mirror_pending)
        self.scrcpy_stop.set_sensitive(self.enabled('scrcpy') and active)
        self.scrcpy_control.set_sensitive(not active and not self.mirror_pending)
        self.scrcpy_status.set_title('Unlocking phone…' if self.mirror_pending else 'Starting scrcpy…' if state.get('state') == 'starting' else
                                     'Phone desktop open in scrcpy' if active and state.get('desktop') else 'Phone app open in scrcpy' if active and state.get('app') else 'Phone screen open in scrcpy' if active else 'scrcpy stopped')
        self.scrcpy_status.set_subtitle('Unlocking with your saved credential before starting scrcpy.' if self.mirror_pending else state.get('error') or ('Close the scrcpy window or press Stop to end sharing.' if active else
            'Enable Phone screen and control (scrcpy) and allow Unity in Shizuku on Android.'))
        self.render_apps()
        self.get_application().update_desktop()

    def start_screen(self, source):
        if source == 'phone':
            if self.mirror_pending or self.scrcpy_state.get('state') in ('starting', 'streaming') or not self.enabled('scrcpy'):
                return
            target = self.path, self.generation
            control = self.scrcpy_control.get_active()
            pending = ((self.path, self.generation), object())
            self.mirror_pending = pending
            self.render_scrcpy(self.scrcpy_state)
            def begin(result):
                if self.mirror_pending is not pending: return
                self.mirror_pending = False
                self.render_scrcpy(self.scrcpy_state)
                if target != (self.path, self.generation) or not self.enabled('scrcpy'): return
                if result and result.get('state') == 'credential_required':
                    self.toasts.add_toast(Adw.Toast(title='Phone still locked. You can unlock it in the scrcpy window.'))
                self.execute('scrcpy', 'start', {'control': control})
            if self.enabled('unlock'): self.unlock_phone(done=begin)
            else: begin(None)
            return
        options = {'source': source}
        if source == 'desktop': options.update(control=self.screen_control_switch.get_active(), blank_display=self.screen_blank_switch.get_active(), extend_display=self.screen_extend_switch.get_active())
        self.execute('screen', 'start', options)

    def start_legacy_phone_screen(self):
        self.open_screen_viewer()
        self.execute('screen', 'start', {'source': 'phone'})

    def stop_screen_sharing(self):
        if self.scrcpy_state.get('state') in ('starting', 'streaming'):
            self.execute('scrcpy', 'stop')
        if self.screen_state.get('state') in ('starting', 'streaming'):
            self.execute('screen', 'stop')

    def toggle_laptop_display(self, *_):
        session = self.screen_state.get('session_id')
        if session:
            self.execute('screen', 'display', {'session_id': session, 'on': not self.screen_state.get('display_on', True)})

    def open_screen_viewer(self):
        if self.screen_viewer:
            self.screen_viewer.present()
            return
        viewer_path = self.path
        self.screen_viewer_path = viewer_path
        viewer = Adw.Window(title='Phone screen', default_width=420, default_height=740,
                            transient_for=self, application=self.get_application())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(Adw.HeaderBar(title_widget=Adw.WindowTitle(title='Phone screen')))
        self.screen_picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, vexpand=True)
        box.append(self.screen_picture)
        stop = Gtk.Button(label='Stop screen sharing', margin_start=12, margin_end=12, margin_top=12, margin_bottom=12)
        stop.connect('clicked', lambda *_: viewer.close())
        box.append(stop)
        viewer.set_content(box)
        self.screen_viewer = viewer
        self.screen_sequence = 0
        def closed(*_):
            self.screen_picture.set_paintable(None)
            self.screen_viewer = self.screen_picture = None
            if self.authorized and viewer_path:
                self.client.call(viewer_path, 'org.unityconnect.Device1', 'Execute', '(sss)',
                    ('screen', 'stop', '{}'), failed=lambda _: None)
            return False
        viewer.connect('close-request', closed)
        viewer.present()
        self.fetch_screen_frame()

    def fetch_screen_frame(self):
        if not self.screen_viewer or self.screen_fetching or self.screen_viewer_path != self.path or not self.enabled('screen'):
            return
        self.screen_fetching = True
        path = self.path
        epoch, viewer = self.screen_epoch, self.screen_viewer
        def complete(value):
            self.screen_fetching = False
            if path != self.path or not self.screen_picture or self.screen_viewer_path != path or not self.enabled('screen') or epoch != self.screen_epoch or viewer is not self.screen_viewer:
                return
            sequence, width, height, jpeg = value
            if sequence <= self.screen_sequence or not (1 <= max(width, height) <= 1280 and width * height <= 921600 and len(jpeg) <= 262144):
                return
            try:
                texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(bytes(jpeg)))
                if (texture.get_width(), texture.get_height()) != (width, height):
                    return
                self.screen_sequence = sequence
                self.screen_picture.set_paintable(texture)
            except GLib.Error as e:
                self.error(e.message)
        self.client.call(path, 'org.unityconnect.Screen1', 'GetFrame', done=complete,
                         failed=lambda _: setattr(self, 'screen_fetching', False))

    def render_screen(self, screen):
        if self.screen_state != screen:
            self.screen_epoch += 1
        self.screen_state = screen
        active = screen.get('state') in ('starting', 'streaming')
        self.share_desktop_button.set_sensitive(self.enabled('screen') and not active)
        self.view_phone_button.set_sensitive(self.enabled('screen') and not active)
        self.stop_screen_button.set_sensitive(self.enabled('screen') and active)
        desktop = active and screen.get('source') == 'desktop'
        self.laptop_display_button.set_label('Turn off' if screen.get('display_on', True) else 'Turn on')
        self.laptop_display_button.set_sensitive(self.enabled('screen') and desktop and screen.get('state') == 'streaming' and screen.get('display_available', False))
        self.screen_control_switch.set_sensitive(not active)
        self.screen_extend_switch.set_sensitive(not active)
        self.screen_blank_switch.set_sensitive(not active and self.screen_control_switch.get_active())
        self.screen_status.set_title(('Sharing computer screen' if screen.get('source') == 'desktop' else 'Viewing phone screen') if active else 'No screen share')
        self.screen_status.set_subtitle(screen.get('error') or screen.get('display_error') or ('Phone is a separate monitor beside the laptop display. Move windows between them in your desktop display settings.' if desktop and screen.get('extended_display') else 'Phone is the primary display; the laptop panel is disabled.' if desktop and screen.get('phone_primary') else 'Laptop display is off; restore it here or on the phone.' if desktop and not screen.get('display_on', True) else 'Approve capture on the sharing device…' if screen.get('state') == 'starting' else
            'Live · Close the viewer or press Stop to end sharing.' if active else 'Enable Screen sharing in the phone’s Screen sharing page, then connect.'))
        if active and screen.get('source') == 'phone' and not self.screen_viewer:
            self.open_screen_viewer()
        if self.screen_picture and (not active or self.screen_viewer_path != self.path):
            self.screen_picture.set_paintable(None)
        self.get_application().update_desktop()

    def render_find_phone(self, state):
        self.find_state = state
        self.find_button.set_label('Stop' if state.get('state') == 'ringing' else 'Ring')
        self.get_application().update_desktop()

    def toggle_find_phone(self, *_):
        target = (self.path, self.generation)
        def finished(result):
            if result is not None and (self.path, self.generation) == target:
                self.render_find_phone(result)
        self.execute('find', 'stop' if self.find_state.get('state') == 'ringing' else 'ring', done=finished)

    def render_audio_route(self, audio):
        self.audio_state = audio
        active = audio.get('state') in ('starting', 'streaming')
        source = audio.get('source', 'desktop')
        if self.audio_pending and self.audio_pending_operation == 'start' and active:
            self.audio_pending = False
        self.audio_updating = True
        if not self.audio_pending:
            self.audio_route.set_active(active and source == 'desktop')
            self.phone_audio_route.set_active(active and source == 'phone')
        self.audio_updating = False
        self.audio_transport.set_sensitive(self.enabled('audio') and not active and not self.audio_pending)
        transport = {'lan': 'Wi-Fi / LAN', 'bluetooth': 'Bluetooth'}.get(audio.get('transport'), 'encrypted connection')
        for row, direction in ((self.audio_route, 'desktop'), (self.phone_audio_route, 'phone')):
            row.set_sensitive(self.enabled('audio') and not self.audio_pending and (not active or source == direction))
            if audio.get('error') and source == direction:
                subtitle = audio['error']
            elif active and source == direction:
                if audio.get('state') == 'starting':
                    subtitle = ('Approve audio sharing on your phone…' if source == 'phone' else 'Connecting audio…')
                else:
                    subtitle = ('Phone media plays on this laptop.' if source == 'phone' else
                                'Laptop sound plays on the phone. Turn off to restore laptop output.')
                subtitle += f' Using {transport}.'
                phone = self.sound_state.get('sound', {})
                if source == 'desktop' and phone.get('available') and phone.get('origin') == 'phone':
                    if phone.get('muted'):
                        subtitle += ' Phone media is muted; unmute it under Device volume.'
                    elif phone.get('volume') == 0:
                        subtitle += ' Phone media volume is 0%; raise it under Device volume.'
            elif self.enabled('audio'):
                subtitle = ('Send laptop sound to your phone using the selected connection.' if direction == 'desktop' else
                            'Approve media audio capture on the phone each time. Some apps block capture; phone speakers may also play.')
                if active:
                    subtitle = 'Stop the current audio stream to change direction.'
            else:
                cap = self.capabilities.get('audio', {})
                subtitle = ('Update the Android companion to enable audio routing.' if cap.get('status') == 'unsupported' else
                            'Enable Phone and laptop audio in the phone’s Media page, then connect.')
            row.set_subtitle(subtitle)
        self.get_application().update_desktop()

    def phone_camera_setup(self):
        helper = Path(__file__).resolve().parents[2] / 'libexec/unity/setup-phone-camera.py'
        if not helper.is_file():
            helper = Path(__file__).resolve().parents[1] / 'scripts/setup-phone-camera.py'
        command = 'sudo python3 ' + shlex.quote(str(helper)) + ' --apply'
        dialog = Adw.AlertDialog(heading='Set up phone camera support',
            body='Your laptop needs the v4l2loopback driver and its utilities, v4l-utils, and FFmpeg. After installing them, run this one-time setup command in a terminal:\n\n' + command +
                 '\n\nThen enable remembered camera access for this laptop in the phone’s Media page, start the camera here, and select “Unity Phone Camera” in your camera or call app. The microphone only needs PipeWire or PulseAudio and pulseaudio-utils.')
        dialog.add_response('close', 'Close')
        dialog.add_response('copy', 'Copy setup command')
        dialog.connect('response', lambda _, response: self.get_clipboard().set(command) if response == 'copy' else None)
        dialog.present(self)

    def render_phone_inputs(self, state):
        self.input_state = state
        self.input_updating = True
        try:
            for kind, row in self.input_rows.items():
                input_state = state.get(kind, {})
                active = input_state.get('state') in ('starting', 'streaming')
                row.set_active(active)
                row.set_sensitive(self.enabled(kind))
                if input_state.get('error'):
                    subtitle = input_state['error']
                elif input_state.get('state') == 'starting':
                    subtitle = 'Connecting… Approve on the phone only if this computer has no remembered access. Turn off to cancel.'
                elif active:
                    name = 'Unity Phone Camera' if kind == 'camera' else 'Unity Phone Microphone'
                    subtitle = 'Select “' + name + '” in your app or laptop settings. Turn off to stop sharing.'
                elif self.enabled(kind):
                    subtitle = 'Share the phone’s ' + kind + ' with laptop apps over Wi-Fi / LAN.'
                else:
                    subtitle = self.capabilities.get(kind, {}).get('reason') or 'Enable Phone ' + kind + ' in the phone’s Media page and update both apps.'
                row.set_subtitle(subtitle)
            self.camera_facing.set_sensitive(self.enabled('camera') and not self.input_rows['camera'].get_active())
        finally:
            self.input_updating = False

    def toggle_phone_input(self, row, _, kind):
        if self.input_updating:
            return
        active = row.get_active()
        data = {'facing': 'front' if self.camera_facing.get_selected() == 1 else 'back'} if active and kind == 'camera' else {}
        self.execute(kind, 'start' if active else 'stop', data, done=lambda _: self.refresh())

    def toggle_audio_route(self, row, _):
        if self.audio_updating or self.audio_pending:
            return
        self.request_audio_route('phone' if row is self.phone_audio_route else 'desktop', row.get_active())

    def request_audio_route(self, source, active):
        if self.audio_pending or source not in ('phone', 'desktop'):
            return
        if not self.enabled('audio'):
            self.render_audio_route(self.audio_state)
            return
        self.audio_pending = True
        self.audio_route.set_sensitive(False)
        self.phone_audio_route.set_sensitive(False)
        self.audio_transport.set_sensitive(False)
        self.audio_pending_operation = 'start' if active else 'stop'
        transport = ('auto', 'lan', 'bluetooth')[min(self.audio_transport.get_selected(), 2)]
        def finished(result):
            self.audio_pending = False
            self.render_audio_route(self.audio_state)
            self.refresh()
        self.execute('audio', 'start' if active else 'stop',
                     {'source': source, 'transport': transport} if active else {}, done=finished)

    def toggle_media(self, *_):
        self.media_action('pause' if self.media_state.get('playing') else 'play')

    def seek_media(self, scale, scroll, value):
        if scale.get_sensitive():
            if self.pending_seek: GLib.source_remove(self.pending_seek)
            player = dict(self.media_state)
            position = int(max(0, min(value, player.get('duration', 0))))
            def submit():
                self.pending_seek = None
                if (player.get('origin'), player.get('session'), player.get('track_id')) == (self.media_state.get('origin'), self.media_state.get('session'), self.media_state.get('track_id')):
                    self.media_action('seek', {'position': position}, quiet=True)
                return False
            self.pending_seek = GLib.timeout_add(200, submit)
        return False

    def open_received_url(self, *_):
        if self.incoming_url and self.incoming_url.startswith(('https://', 'http://')):
            Gio.AppInfo.launch_default_for_uri_async(self.incoming_url, None, None,
                lambda obj, result: Gio.AppInfo.launch_default_for_uri_finish(result))

    def open_received_file(self, *_):
        if self.received_path:
            file = Gio.File.new_for_path(self.received_path)
            Gio.AppInfo.launch_default_for_uri_async(file.get_uri(), None, None, None)

    def choose_file(self, *_):
        dialog = Gtk.FileDialog(title='Send to device')
        def selected(dialog, result):
            try:
                files = dialog.open_multiple_finish(result)
                self.select_files([files.get_item(i) for i in range(files.get_n_items())])
            except GLib.Error as e:
                if not e.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.error(e.message)
        dialog.open_multiple(self, None, selected)

    def select_files(self, files):
        """Picker and window drops share validation and retain files until acknowledged."""
        accepted, errors = False, []
        for file in files:
            try:
                path = file.get_path()
                if not path:
                    raise ValueError('Copy remote files to this computer before sending them.')
                # The daemon opens with O_NOFOLLOW. Resolve an explicitly selected
                # symlink first, just as unityctl send does.
                path = Path(path).resolve(strict=True)
                info = path.stat()
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f'{path.name}: select a file. Compress folders before sending.')
                name = path.name
                if len(name.encode('utf-8')) > 255 or any(c == '\\' or ord(c) < 32 or 127 <= ord(c) <= 159 for c in name):
                    raise ValueError(f'{name}: this filename cannot be transferred. Rename it first.')
                path = str(path)
                if path not in self.pending_files:
                    self.pending_files.append(path)
                accepted = True
            except (OSError, RuntimeError, ValueError) as e:
                errors.append(str(e))
        if accepted:
            self.file_send_error = ''
            self.file_send_notice = ''
            self.pages['files'].set_visible(True)
            self.nav.select_row(self.pages['files'])
            self.present()
        self.render_file_selection()
        if errors:
            self.error('\n'.join(errors[:3]))
        return accepted

    def render_file_selection(self):
        self.clear(self.pending_file_list)
        for path in self.pending_files:
            row = Adw.ActionRow(title=Path(path).name, subtitle=path)
            row.set_title_lines(2)
            row.set_subtitle_lines(2)
            remove = icon_button('list-remove-symbolic', 'Remove file',
                lambda _, p=path: self.remove_selected_file(p), 'flat')
            remove.set_sensitive(not self.file_sending)
            row.add_suffix(remove)
            self.pending_file_list.append(row)
        self.pending_file_list.set_visible(bool(self.pending_files))
        count = len(self.pending_files)
        self.file_send_row.set_title(f'{count} file{"s" if count != 1 else ""} selected' if count else 'No files selected')
        device = self.devices.get(self.path, {})
        if self.file_sending:
            detail = f'Sending to {device.get("Name", "device")}…'
        elif self.file_send_error:
            detail = self.file_send_error
        elif not self.authorized:
            detail = 'Allow Unity access, then send your selected files.'
        elif not device.get('Connected'):
            detail = 'Connect a paired device, then send your selected files.'
        elif not self.enabled('files'):
            detail = self.capabilities.get('files', {}).get('reason') or 'Enable file transfers on both devices.'
        else:
            detail = self.file_send_notice or f'Ready to send to {device.get("Name", "device")}.'
        self.file_send_row.set_subtitle(detail)
        self.file_send_button.set_sensitive(bool(count and self.enabled('files') and not self.file_sending))

    def remove_selected_file(self, path):
        if not self.file_sending and path in self.pending_files:
            self.pending_files.remove(path)
            self.render_file_selection()

    def send_selected_files(self, *_):
        if self.file_sending or not self.pending_files or not self.enabled('files'):
            return
        self.file_sending = True
        self.file_send_error = self.file_send_notice = ''
        self.file_send_token += 1
        self.send_next_file(self.file_send_token, self.path, self.generation)

    def send_next_file(self, token, device, generation):
        if token != self.file_send_token:
            return
        if self.path != device or self.generation != generation or not self.enabled('files'):
            self.file_send_failed(token, 'Transfer interrupted. Reconnect and send the remaining files again.')
            return
        if not self.pending_files:
            self.file_sending = False
            self.file_send_notice = f'Files sent to {self.devices.get(device, {}).get("Name", "device")}.'
            self.render_file_selection()
            return
        source = self.pending_files[0]
        self.file_status.set_title('Preparing file…')
        self.file_status.set_subtitle(Path(source).name)
        self.render_file_selection()
        def completed(result):
            if token != self.file_send_token:
                return
            if result is None:
                self.file_send_failed(token, 'Transfer failed. Your file is still selected; check the error and try again.')
                return
            self.pending_files.remove(source)
            self.send_next_file(token, device, generation)
        meta = {'feature': 'files', 'action': 'send', 'device': device, 'generation': generation,
                'done': completed, 'quiet': False}
        self.client.call(device, 'org.unityconnect.Transfer1', 'SendFile', '(s)', (source,),
            lambda path: self.started(path, meta), failed=lambda message: self.file_send_failed(token, message))

    def file_send_failed(self, token, message):
        if token != self.file_send_token:
            return
        self.file_sending = False
        self.file_send_error = message
        self.file_status.set_title('Transfer failed')
        self.file_status.set_subtitle(message)
        self.render_file_selection()
        self.error(message)

    def discover(self, *_):
        self.pairing_active = True
        self.client.manager('StartDiscovery', '(u)', (120,), lambda _: self.client.manager('PairingInfo', done=self.pairing))

    def pairing(self, s):
        info = json.loads(s)
        bluetooth = info.get('bluetooth', {})
        addresses = [a.get('address', '') for a in bluetooth.get('adapters', []) if a.get('powered')]
        bt_text = 'Bluetooth: ' + ', '.join(addresses) if addresses else 'Bluetooth: ' + (bluetooth.get('reason') or 'Turn on Bluetooth in system settings')
        self.pair_info.set_label(f"{bt_text}\nPorts: {', '.join(str(p) for p in info.get('network', {}).get('ports', [info['port']]))}\nEncrypted address discovery over the paired connection.\nCompare this TLS fingerprint on the phone:\n{info['fingerprint']}")
        self.clear(self.pair_requests)
        for pending in info['pending']:
            row = Adw.ActionRow(title=pending['name'], subtitle=pending['id'])
            button = Gtk.Button(label='Approve', valign=Gtk.Align.CENTER)
            button.connect('clicked', lambda _, id=pending['id']: self.client.manager('ApprovePairing', '(sb)', (id, True)))
            row.add_suffix(button)
            self.pair_requests.append(row)

    def unpair(self, *_):
        if not self.path:
            return
        dialog = Adw.AlertDialog(heading='Unpair this device?', body='The phone will lose access until you pair it again.')
        dialog.add_response('cancel', 'Cancel')
        dialog.add_response('unpair', 'Unpair')
        dialog.set_response_appearance('unpair', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect('response', lambda _, response: self.client.manager('Unpair', '(s)',
            (self.devices[self.path]['Id'],)) if response == 'unpair' else None)
        dialog.present(self)


class StatusIndicator:
    """GTK4-compatible AppIndicator, using the session bus and the app's actions.

    GNOME's AppIndicator extension renders the popup; no GTK3 library or helper
    process is needed. Item IDs remain stable across updates and are never reused
    for another device, so a click from an old popup cannot control a new phone.
    """
    ITEM_PATH = '/StatusNotifierItem'
    MENU_PATH = '/org/unityconnect/IndicatorMenu'
    ITEM_IFACE = 'org.kde.StatusNotifierItem'
    MENU_IFACE = 'com.canonical.dbusmenu'
    WATCHER = 'org.kde.StatusNotifierWatcher'
    XML = '''<node>
      <interface name="org.kde.StatusNotifierItem">
        <property name="Category" type="s" access="read"/>
        <property name="Id" type="s" access="read"/>
        <property name="Title" type="s" access="read"/>
        <property name="Status" type="s" access="read"/>
        <property name="WindowId" type="i" access="read"/>
        <property name="IconName" type="s" access="read"/>
        <property name="IconThemePath" type="s" access="read"/>
        <property name="IconPixmap" type="a(iiay)" access="read"/>
        <property name="OverlayIconName" type="s" access="read"/>
        <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
        <property name="AttentionIconName" type="s" access="read"/>
        <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
        <property name="AttentionMovieName" type="s" access="read"/>
        <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
        <property name="ItemIsMenu" type="b" access="read"/>
        <property name="Menu" type="o" access="read"/>
        <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
        <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
        <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
        <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
        <method name="ProvideXdgActivationToken"><arg type="s" direction="in"/></method>
        <signal name="NewToolTip"/>
      </interface>
      <interface name="com.canonical.dbusmenu">
        <property name="Version" type="u" access="read"/>
        <property name="TextDirection" type="s" access="read"/>
        <property name="Status" type="s" access="read"/>
        <property name="IconThemePath" type="as" access="read"/>
        <method name="GetLayout">
          <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
          <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/>
        </method>
        <method name="GetGroupProperties">
          <arg type="ai" direction="in"/><arg type="as" direction="in"/><arg type="a(ia{sv})" direction="out"/>
        </method>
        <method name="GetProperty">
          <arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/>
        </method>
        <method name="Event">
          <arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/><arg type="u" direction="in"/>
        </method>
        <method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
        <method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
        <method name="AboutToShowGroup">
          <arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/>
        </method>
        <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
      </interface>
    </node>'''

    def __init__(self, app):
        self.app = app
        self.bus = app.get_dbus_connection()
        self.ready = self.closed = False
        self.host_available = False
        self.owner = self.proxy = None
        self.activation_token = None
        self.revision = 0
        self.ids, self.nodes = {}, {0: ({}, [], None, None)}
        self.signature = None
        self.description = 'Unity'
        info = Gio.DBusNodeInfo.new_for_xml(self.XML)
        self.registrations = [self.bus.register_object(path, info.lookup_interface(interface),
            self.method, self.get_property, None) for path, interface in
            [(self.ITEM_PATH, self.ITEM_IFACE), (self.MENU_PATH, self.MENU_IFACE)]]
        self.watch = Gio.bus_watch_name_on_connection(self.bus, self.WATCHER,
            Gio.BusNameWatcherFlags.NONE, self.appeared, self.vanished)

    def get_property(self, bus, sender, path, interface, name):
        if interface == self.MENU_IFACE:
            values = {'Version': ('u', 3), 'TextDirection': ('s', 'ltr'),
                      'Status': ('s', 'normal'), 'IconThemePath': ('as', [])}
        else:
            values = {key: ('s', '') for key in ('IconThemePath', 'OverlayIconName',
                      'AttentionIconName', 'AttentionMovieName')}
            values.update({key: ('a(iiay)', []) for key in ('IconPixmap', 'OverlayIconPixmap', 'AttentionIconPixmap')})
            values.update({'Category': ('s', 'Communications'), 'Id': ('s', 'org.unityconnect.Unity'),
                'Title': ('s', 'Unity'), 'Status': ('s', 'Active'), 'WindowId': ('i', 0),
                'IconName': ('s', 'org.unityconnect.Unity-symbolic'), 'ItemIsMenu': ('b', True),
                'Menu': ('o', self.MENU_PATH),
                'ToolTip': ('(sa(iiay)ss)', ('org.unityconnect.Unity-symbolic', [], 'Unity', self.description))})
        return GLib.Variant(*values[name])

    def appeared(self, bus, name, owner):
        self.owner = owner
        Gio.DBusProxy.new(bus, Gio.DBusProxyFlags.DO_NOT_AUTO_START, None, owner,
            '/StatusNotifierWatcher', self.WATCHER, None, self.proxy_created, owner)

    def proxy_created(self, source, result, owner):
        try:
            proxy = Gio.DBusProxy.new_finish(result)
        except GLib.Error:
            return
        if self.closed or self.owner != owner:
            return
        self.proxy = proxy
        host = proxy.get_cached_property('IsStatusNotifierHostRegistered')
        self.host_available = bool(host and host.unpack())
        proxy.connect('g-signal', self.host_signal)
        proxy.connect('g-properties-changed', self.host_properties)
        self.register()

    def host_properties(self, proxy, changed, invalidated):
        if proxy != self.proxy:
            return
        if 'IsStatusNotifierHostRegistered' in changed.unpack() or 'IsStatusNotifierHostRegistered' in invalidated:
            host = proxy.get_cached_property('IsStatusNotifierHostRegistered')
            self.host_available = bool(host and host.unpack())
            self.register()

    def host_signal(self, proxy, sender, name, parameters):
        if proxy != self.proxy:
            return
        if name == 'StatusNotifierHostRegistered':
            self.host_available = True
            self.register()
        elif name == 'StatusNotifierHostUnregistered':
            self.host_available = False
            self.set_ready(False)

    def register(self):
        if not self.host_available:
            self.set_ready(False)
            return
        if self.ready:
            return
        owner = self.owner
        def registered(bus, result):
            try:
                bus.call_finish(result)
            except GLib.Error:
                return
            if not self.closed and self.owner == owner and self.host_available:
                self.set_ready(True)
        self.bus.call(owner, '/StatusNotifierWatcher', self.WATCHER, 'RegisterStatusNotifierItem',
            GLib.Variant('(s)', (self.ITEM_PATH,)), None, Gio.DBusCallFlags.NONE, 5000, None, registered)

    def set_ready(self, ready):
        was_ready, self.ready = self.ready, ready
        if was_ready and not ready and not self.closed:
            win = self.app.main_window()
            if win and not win.get_visible() and not win.popup_only:
                win.present()

    def vanished(self, *args):
        self.owner = self.proxy = None
        self.host_available = False
        self.set_ready(False)

    def update(self, items, description):
        signature = (repr(items), description)
        if signature == self.signature:
            return
        self.signature = signature
        self.description = description
        nodes = {}
        def add(item, parent=()):
            key = (*parent, item['key'])
            if key not in self.ids:
                self.ids[key] = len(self.ids) + 1
            ident = self.ids[key]
            children = [add(child, key) for child in item.get('children', [])]
            props = {k: GLib.Variant('b' if isinstance(v, bool) else 'i' if isinstance(v, int) else 's', v)
                     for k, v in item.get('props', {}).items()}
            if children: props['children-display'] = GLib.Variant('s', 'submenu')
            nodes[ident] = (props, children, item.get('action'), item.get('target'))
            return ident
        children = [add(item) for item in items]
        nodes[0] = ({'children-display': GLib.Variant('s', 'submenu')}, children, None, None)
        self.nodes = nodes
        self.revision += 1
        self.bus.emit_signal(None, self.MENU_PATH, self.MENU_IFACE, 'LayoutUpdated', GLib.Variant('(ui)', (self.revision, 0)))
        self.bus.emit_signal(None, self.ITEM_PATH, self.ITEM_IFACE, 'NewToolTip', None)

    def properties(self, ident, names):
        props = self.nodes[ident][0]
        return {key: value for key, value in props.items() if not names or key in names}

    def layout(self, ident, depth, names):
        children = [] if depth == 0 else [GLib.Variant('(ia{sv}av)', self.layout(child, depth - 1, names))
                                        for child in self.nodes[ident][1]]
        return ident, self.properties(ident, names), children

    def event(self, ident, event, data, timestamp):
        if ident not in self.nodes:
            return False
        props, children, action, target = self.nodes[ident]
        if event == 'clicked' and action and props.get('enabled', GLib.Variant('b', True)).unpack():
            # GAction also checks current permission/connection state.
            self.activate(action, target)
        return True

    def activate(self, action, target=None):
        win = self.app.main_window()
        if win and self.activation_token:
            win.set_startup_id(self.activation_token)
        self.activation_token = None
        self.app.activate_action(action, GLib.Variant('s', target) if target is not None else None)

    def method(self, bus, sender, path, interface, method, parameters, invocation):
        args = parameters.unpack()
        try:
            if interface == self.ITEM_IFACE:
                if method == 'ProvideXdgActivationToken':
                    self.activation_token = args[0]
                elif method in ('Activate', 'SecondaryActivate'):
                    self.activate('show')
                invocation.return_value(None)
            elif method == 'GetLayout':
                invocation.return_value(GLib.Variant('(u(ia{sv}av))', (self.revision, self.layout(*args))))
            elif method == 'GetGroupProperties':
                invocation.return_value(GLib.Variant('(a(ia{sv}))', ([(i, self.properties(i, args[1]))
                    for i in (args[0] or self.nodes) if i in self.nodes],)))
            elif method == 'GetProperty':
                invocation.return_value(GLib.Variant('(v)', (self.properties(args[0], [args[1]])[args[1]],)))
            elif method == 'Event':
                self.event(*args); invocation.return_value(None)
            elif method == 'EventGroup':
                errors = [event[0] for event in args[0] if not self.event(*event)]
                invocation.return_value(GLib.Variant('(ai)', (errors,)))
            elif method == 'AboutToShow':
                invocation.return_value(GLib.Variant('(b)', (False,)))
            elif method == 'AboutToShowGroup':
                invocation.return_value(GLib.Variant('(aiai)', ([], [i for i in args[0] if i not in self.nodes])))
        except (KeyError, ValueError) as error:
            invocation.return_dbus_error(self.MENU_IFACE + '.InvalidItem', str(error))

    def close(self):
        self.closed = True
        Gio.bus_unwatch_name(self.watch)
        for registration in self.registrations:
            self.bus.unregister_object(registration)


def launch_messages(device):
    """Keep old notification links working by opening the standalone client."""
    helper = Path(__file__).resolve().parents[2]/'libexec/unity/unityctl'
    if not helper.is_file(): helper = Path(GLib.find_program_in_path('unityctl') or '/nonexistent')
    try:
        Gio.Subprocess.new([str(helper), 'launch-messages', '--device='+device], Gio.SubprocessFlags.NONE)
        return 0
    except GLib.Error as error:
        print('Could not open Unity Messages: '+error.message, file=sys.stderr)
        return 1


class App(Adw.Application):
    # SMS conversations belong to the standalone Unity Messages app.
    PAGE_TITLES = {'overview': 'Overview', 'notifications': 'Notifications',
        'files': 'Files', 'apps': 'Apps', 'photos': 'Gallery', 'connectivity': 'Connectivity',
        'media': 'Media', 'remote': 'Remote Control', 'firefox': 'Firefox', 'settings': 'Settings'}
    MENU_TITLES = {'file': 'File', 'phone': 'Phone', 'media': 'Media', 'screen': 'Screen',
                   'view': 'View', 'settings': 'Settings', 'help': 'Help'}
    DEFAULT_PREFERENCES = {'keep_running': True, 'show_status': True, 'appearance': 'system', 'audio_transport': 'auto', 'apps_screen_off': False}
    FEATURE_TITLES = {'sms': 'Unity Messages Bridge', 'urls': 'Link Sharing', 'find': 'Find Phone', 'files': 'File Transfers',
        'browsing': 'Browse Phone Files', 'photos': 'Photos and Videos', 'audio': 'Audio Streaming',
        'camera': 'Phone Camera', 'microphone': 'Phone Microphone',
        'media': 'Phone Playback Controls', 'desktop_media': 'Laptop Playback Controls', 'sound': 'Device Volume',
        'scrcpy': 'Phone Screen (scrcpy)', 'apps': 'Phone Apps', 'unlock': 'Wake and Unlock Phone', 'screen': 'Screen Sharing', 'remote_input': 'Remote Input', 'lock': 'Lock Phone', 'ringer': 'Phone Ringer and DND',
        'clipboard': 'Automatic Clipboard Sync', 'notifications': 'Phone Notifications', 'continuity': 'App Continuity',
        'notification_actions': 'Notification Actions', 'call_notifications': 'Unity Phone Status Bridge', 'call_control': 'Unity Phone Bridge',
        'samsung_routines': 'Samsung Routines', 'phone_connectivity': 'Phone Connections', 'hotspot': 'Internet Sharing',
        'media_artwork': 'Media Artwork'}

    def __init__(self):
        super().__init__(application_id='org.unityconnect.Unity', flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.indicator = None
        self.desktop_source = None
        self.preferences = dict(self.DEFAULT_PREFERENCES)
        self.menu_signatures = {}
        self.feature_actions = {}
        self.feature_pending = set()
        self.add_main_option('open-messages', 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING, 'Open Unity Messages for a phone', 'DEVICE')
        self.add_main_option('open-notifications', 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING, 'Open notifications for a phone', 'DEVICE')

    def do_startup(self):
        Adw.Application.do_startup(self)
        self.load_preferences()
        for name, callback, accel in [
                ('quit', lambda: self.quit(), '<primary>q'),
                ('show', self.activate, '<primary>o'),
                ('send-files', self.send_files, '<primary>u'),
                ('find-phone', lambda: self.main_window().toggle_find_phone(), '<primary>f'),
                ('stop-screen', lambda: self.main_window().stop_screen_sharing(), None),
                ('refresh', lambda: self.main_window().changed(ROOT), '<primary>r'),
                ('discover', self.discover, None),
                ('wellbeing', self.open_wellbeing, None),
                ('about', self.show_about, None)]:
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', lambda action, parameter, callback=callback: callback())
            self.add_action(action)
            if accel: self.set_accels_for_action('app.' + name, [accel])
        for page in self.PAGE_TITLES:
            action = Gio.SimpleAction.new('page-' + page, None)
            action.connect('activate', lambda action, parameter, page=page: self.show_page(page))
            self.add_action(action)
        self.set_accels_for_action('app.page-settings', ['<primary>comma'])
        device = Gio.SimpleAction.new_stateful('device', GLib.VariantType.new('s'), GLib.Variant('s', ''))
        device.connect('activate', self.select_device)
        device.connect('change-state', self.select_device)
        self.add_action(device)
        self.add_quick_actions()
        menu = Gio.Menu()
        self.menu_models = {key: Gio.Menu() for key in self.MENU_TITLES}
        for key, title in self.MENU_TITLES.items(): menu.append_submenu(title, self.menu_models[key])
        self.set_menubar(menu)
        if self.get_dbus_connection():
            self.indicator = StatusIndicator(self)
        self.connect('window-removed', lambda *_: self.update_desktop())
        self.connect('window-added', self.add_file_drop_target)
        self.update_desktop()
        # Let GApplication release its registration when a launcher/session
        # manager terminates the window, just as it does for a normal close.
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM,
                           lambda: (self.quit(), False)[1])

    def do_activate(self):
        win = self.main_window()
        if not win:
            win = Window(self)
        win.popup_only = False
        win.present()
        self.update_desktop()

    def main_window(self):
        return next((w for w in self.get_windows() if isinstance(w, Window)), None)

    def keep_in_background(self, win):
        return bool(self.preferences['keep_running'] and self.indicator and self.indicator.ready and not win.popup_only)

    def show_page(self, page):
        self.activate()
        win = self.main_window()
        win.nav.select_row(win.pages[page])

    def send_files(self):
        self.show_page('files')
        self.main_window().choose_file()

    def discover(self):
        self.show_page('settings')
        self.main_window().discover()

    def show_about(self):
        self.activate()
        Adw.AboutDialog(application_name='Unity', application_icon='org.unityconnect.Unity',
            comments='Connect with your phone. Local. Private. Connected.',
            website='https://github.com/MukhilDharan5/Unity_Linux', license_type=Gtk.License.GPL_3_0).present(self.main_window())

    def select_device(self, action, target):
        win = self.main_window()
        path = target.unpack()
        if win and path in win.devices:
            win.device_dropdown.set_selected(list(win.devices).index(path))
            self.update_desktop()

    def load_preferences(self):
        self.preference_path = Path(GLib.get_user_config_dir()) / 'unity/desktop.json'
        try:
            saved = json.loads(self.preference_path.read_text())
            if isinstance(saved, dict):
                for key, default in self.DEFAULT_PREFERENCES.items():
                    value = saved.get(key, default)
                    if self.valid_preference(key, value): self.preferences[key] = value
        except (OSError, ValueError):
            pass
        self.apply_appearance()

    @staticmethod
    def valid_preference(key, value):
        return (type(value) is bool if key in ('keep_running', 'show_status', 'apps_screen_off') else
                value in ('system', 'light', 'dark') if key == 'appearance' else
                value in ('auto', 'lan', 'bluetooth') if key == 'audio_transport' else False)

    def apply_appearance(self):
        Adw.StyleManager.get_default().set_color_scheme({'system': Adw.ColorScheme.DEFAULT,
            'light': Adw.ColorScheme.FORCE_LIGHT, 'dark': Adw.ColorScheme.FORCE_DARK}[self.preferences['appearance']])

    def set_preference(self, key, value):
        if not self.valid_preference(key, value): return
        if self.preferences[key] != value:
            updated = dict(self.preferences, **{key: value})
            try:
                self.preference_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                Gio.File.new_for_path(str(self.preference_path)).replace_contents(
                    (json.dumps(updated, indent=2) + '\n').encode(), None, False, Gio.FileCreateFlags.PRIVATE, None)
            except (OSError, GLib.Error) as error:
                win = self.main_window()
                if win: win.error('Could not save desktop settings: ' + str(error))
                self.update_desktop()
                return
            self.preferences = updated
            self.apply_appearance()
        if key == 'keep_running' and not value:
            win = self.main_window()
            if win and not win.get_visible() and not win.popup_only: win.present()
        self.update_desktop()

    def add_action_handler(self, name, callback, parameter=None, state=None):
        parameter_type = GLib.VariantType.new(parameter) if parameter else None
        action = (Gio.SimpleAction.new_stateful(name, parameter_type, GLib.Variant('b' if type(state) is bool else 's', state))
                  if state is not None else Gio.SimpleAction.new(name, parameter_type))
        def activated(action, value):
            if not action.get_enabled(): return
            callback(value.unpack() if value is not None else not action.get_state().unpack() if type(state) is bool else None)
            self.update_desktop()
        action.connect('activate', activated)
        if state is not None: action.connect('change-state', activated)
        self.add_action(action)

    def add_quick_actions(self):
        handlers = {
            'share-link': (lambda w, _: self.share_link(), None, None),
            'browse-files': (lambda w, _: (self.show_page('files'), w.execute('browsing', 'list', {'id': ''}, done=w.show_browser)), None, None),
            'open-received-file': (lambda w, _: w.open_received_file(), None, None),
            'lock-phone': (lambda w, _: w.execute('lock', 'lock'), None, None),
            'unlock-phone': (lambda w, _: w.unlock_phone(), None, None),
            'mirror-phone': (lambda w, _: w.start_screen('phone'), None, None),
            'hotspot-on': (lambda w, _: w.request_phone_hotspot(True), None, None),
            'hotspot-off': (lambda w, _: w.request_phone_hotspot(False), None, None),
            'disconnect-bluetooth': (self.disconnect_bluetooth, 's', None),
            'refresh-connections': (lambda w, _: w.execute('phone_connectivity', 'refresh'), None, None),
            'ringer-mode': (lambda w, mode: w.execute('ringer', 'set', {'mode': mode})
                if mode in ('normal', 'vibrate', 'silent', 'dnd', 'off') else None, 's', ''),
            'media-play-pause': (lambda w, _: w.toggle_media(), None, None),
            'media-previous': (lambda w, _: w.media_action('previous'), None, None),
            'media-next': (lambda w, _: w.media_action('next'), None, None),
            'media-player': (self.select_player, 's', ''),
            'audio-start': (self.start_audio, 's', None),
            'audio-stop': (lambda w, _: w.request_audio_route(w.audio_state.get('source', 'desktop'), False), None, None),
            'screen-start': (self.start_screen_mode, 's', None),
            'laptop-display': (lambda w, _: w.toggle_laptop_display(), None, None),
            'firefox-enabled': (lambda w, desired: w.firefox_switch.set_active(desired), None, False),
        }
        for source, prefix in [('phone', 'phone'), ('desktop', 'laptop')]:
            handlers[prefix + '-muted'] = (lambda w, desired, source=source: self.set_muted(w, source, desired), None, False)
            for direction, amount in [('up', 10), ('down', -10)]:
                handlers[prefix + '-volume-' + direction] = (lambda w, _, source=source, amount=amount:
                    self.change_volume(w, source, amount), None, None)
        self.quick_handlers = handlers
        for name, (_, parameter, state) in handlers.items():
            self.add_action_handler(name, lambda value, name=name: self.run_quick_action(name, value), parameter, state)
        for action, key in [('keep-running', 'keep_running'), ('show-status', 'show_status'),
                            ('appearance', 'appearance'), ('audio-transport', 'audio_transport')]:
            value = self.preferences[key]
            self.add_action_handler(action, lambda value, key=key: self.set_preference(key, value),
                                    's' if type(value) is str else None, value)
        self.set_accels_for_action('app.share-link', ['<primary>l'])

    def action_availability(self, win):
        if win is None or not hasattr(win, 'client'):
            return {name: False for name in self.quick_handlers}
        active_screen = win.screen_state.get('state') in ('starting', 'streaming')
        active_audio = win.audio_state.get('state') in ('starting', 'streaming')
        available = {'share-link': win.enabled('urls'),
            'browse-files': win.enabled('browsing'), 'open-received-file': bool(win.authorized and win.received_path),
            'lock-phone': win.enabled('lock'), 'unlock-phone': win.enabled('unlock'),
            'mirror-phone': win.enabled('scrcpy') and not win.mirror_pending and win.scrcpy_state.get('state') not in ('starting', 'streaming'), 'hotspot-on': win.enabled('samsung_routines') and not win.hotspot_command_pending,
            'hotspot-off': win.enabled('samsung_routines') and not win.hotspot_command_pending,
            'disconnect-bluetooth': win.enabled('samsung_routines') and bool(win.phone_device_rows),
            'refresh-connections': win.enabled('phone_connectivity'), 'ringer-mode': win.enabled('ringer'),
            'media-play-pause': win.media_toggle.get_sensitive(), 'media-previous': win.media_previous.get_sensitive(),
            'media-next': win.media_next.get_sensitive(), 'media-player': bool(win.authorized and win.media_players),
            'audio-start': win.enabled('audio') and not active_audio and not win.audio_pending,
            'audio-stop': win.enabled('audio') and active_audio and not win.audio_pending,
            'screen-start': win.enabled('screen') and not active_screen,
            'laptop-display': win.laptop_display_button.get_sensitive(),
            'firefox-enabled': win.authorized and win.firefox_switch.get_sensitive()}
        hotspot = win.phone_connectivity_state.get('hotspot_enabled')
        available['hotspot-on'] = available['hotspot-on'] and hotspot is not True
        available['hotspot-off'] = available['hotspot-off'] and hotspot is not False
        for source, prefix in [('phone', 'phone'), ('desktop', 'laptop')]:
            allowed = win.sound_widgets[source]['mute'].get_sensitive()
            sound = win.sound_state.get('sound' if source == 'phone' else 'desktop_sound', {})
            available[prefix + '-muted'] = allowed
            available[prefix + '-volume-up'] = allowed and sound.get('volume', 0) < 100
            available[prefix + '-volume-down'] = allowed and sound.get('volume', 0) > 0
        return available

    def run_quick_action(self, name, value):
        win = self.main_window()
        if self.action_availability(win).get(name): self.quick_handlers[name][0](win, value)

    def set_muted(self, win, source, desired):
        sound = win.sound_state.get('sound' if source == 'phone' else 'desktop_sound', {})
        if sound.get('muted', False) != desired: win.mute_sound(source)

    def change_volume(self, win, source, amount):
        sound = win.sound_state.get('sound' if source == 'phone' else 'desktop_sound', {})
        data = {'source': source, 'volume': max(0, min(100, sound.get('volume', 0) + amount))}
        if source == 'desktop': data['output'] = sound.get('output', '')
        win.execute('sound', 'volume', data, quiet=True)

    def disconnect_bluetooth(self, win, address):
        row = win.phone_device_rows.get(address)
        if row and row.get_sensitive() and address not in win.bluetooth_commands_pending:
            win.request_bluetooth_disconnect(address)

    def select_player(self, win, target):
        for index, player in enumerate(win.media_players):
            if json.dumps([player.get('origin'), player.get('session', '')]) == target:
                win.media_picker.set_selected(index)
                break

    def start_audio(self, win, source):
        if source in ('desktop', 'phone'):
            win.request_audio_route(source, True)

    def start_screen_mode(self, win, mode):
        if mode not in ('phone', 'view', 'control', 'extend', 'primary'): return
        if mode != 'phone':
            win.screen_extend_switch.set_active(mode == 'extend')
            win.screen_control_switch.set_active(mode != 'view')
            win.screen_blank_switch.set_active(mode == 'primary')
        win.start_screen('phone' if mode == 'phone' else 'desktop')

    def share_link(self):
        self.activate()
        win = self.main_window()
        target = (win.path, win.generation)
        entry = Gtk.Entry(placeholder_text='https://example.com', activates_default=True)
        dialog = Adw.AlertDialog(heading='Send a link to your phone',
            body='Open a web page on ' + win.devices.get(win.path, {}).get('Name', 'your phone') + '.')
        dialog.set_extra_child(entry)
        dialog.add_response('cancel', 'Cancel'); dialog.add_response('send', 'Send Link')
        dialog.set_response_appearance('send', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('send'); dialog.set_close_response('cancel')
        def valid_link():
            try:
                uri = GLib.Uri.parse(entry.get_text().strip(), GLib.UriFlags.NONE)
                return uri.get_scheme() in ('http', 'https') and bool(uri.get_host())
            except GLib.Error: return False
        entry.connect('changed', lambda *_: dialog.set_response_enabled('send', valid_link()))
        dialog.set_response_enabled('send', False)
        def response(dialog, response):
            if response != 'send' or not valid_link(): return
            if target != (win.path, win.generation) or not win.enabled('urls'):
                win.error('The selected phone changed or disconnected. Open Send Link again.')
                return
            win.execute('urls', 'open', {'url': entry.get_text().strip()})
        dialog.connect('response', response)
        dialog.present(win)

    def set_feature(self, feature, enabled):
        win = self.main_window()
        if not win or not win.authorized or not win.path: return
        cap = win.capabilities.get(feature, {})
        token = (win.path, win.generation, feature)
        if cap.get('status') not in ('available', 'disabled', 'user_action_required') or token in self.feature_pending: return
        if (cap['status'] != 'disabled') == enabled: return
        self.feature_pending.add(token)
        path = win.path
        def finished(message=None):
            self.feature_pending.discard(token)
            if message and (win.path, win.generation) == token[:2]: win.error(message)
            win.changed(path); self.update_desktop()
        win.client.call(path, 'org.unityconnect.Device1', 'SetFeatureEnabled', '(sb)', (feature, enabled),
                        lambda _: finished(), failed=finished)
        self.update_desktop()

    def update_desktop(self):
        # Coalesce all widget/state renders into one menu update after the full
        # device snapshot has been applied, including during window construction.
        if self.desktop_source is None:
            self.desktop_source = GLib.idle_add(self.sync_desktop)

    def sync_desktop(self):
        self.desktop_source = None
        win = self.main_window()
        valid = win is not None and hasattr(win, 'client')
        path = win.path if valid else ''
        availability = self.action_availability(win)
        availability.update({
            'find-phone': valid and win.enabled('find'),
            'stop-screen': valid and ((win.enabled('screen') and win.screen_state.get('state') in ('starting', 'streaming'))
                or (win.enabled('scrcpy') and win.scrcpy_state.get('state') in ('starting', 'streaming'))),
            'refresh': valid and win.authorized, 'discover': valid and win.authorized,
            'device': valid and bool(win.devices),
            'audio-transport': valid and win.audio_transport.get_sensitive()})
        for name, enabled in availability.items(): self.lookup_action(name).set_enabled(bool(enabled))
        for page in self.PAGE_TITLES:
            self.lookup_action('page-' + page).set_enabled(bool(valid and win.pages[page].get_visible()))
        self.lookup_action('device').set_state(GLib.Variant('s', path or ''))
        for name, key in [('keep-running', 'keep_running'), ('show-status', 'show_status'),
                          ('appearance', 'appearance'), ('audio-transport', 'audio_transport')]:
            value = self.preferences[key]
            self.lookup_action(name).set_state(GLib.Variant('b' if type(value) is bool else 's', value))
        if valid:
            win.desktop_preferences_updating = True
            win.background_switch.set_active(self.preferences['keep_running'])
            win.indicator_status_switch.set_active(self.preferences['show_status'])
            win.appearance_combo.set_selected(['system', 'light', 'dark'].index(self.preferences['appearance']))
            win.audio_transport.set_selected(['auto', 'lan', 'bluetooth'].index(self.preferences['audio_transport']))
            win.apps_screen_off.set_active(self.preferences['apps_screen_off'])
            win.desktop_preferences_updating = False
        self.lookup_action('ringer-mode').set_state(GLib.Variant('s', win.ringer_state.get('mode', '') if valid else ''))
        self.lookup_action('firefox-enabled').set_state(GLib.Variant('b', bool(valid and win.firefox_status.get('enabled'))))
        player = win.media_state if valid else {}
        self.lookup_action('media-player').set_state(GLib.Variant('s', json.dumps([player.get('origin'), player.get('session', '')])))
        for source, prefix in [('phone', 'phone'), ('desktop', 'laptop')]:
            sound = win.sound_state.get('sound' if source == 'phone' else 'desktop_sound', {}) if valid else {}
            self.lookup_action(prefix + '-muted').set_state(GLib.Variant('b', bool(sound.get('muted'))))
        for feature, cap in (win.capabilities.items() if valid else []):
            if feature in ('call_control', 'call_notifications'): continue
            if feature not in self.feature_actions and cap.get('status') in ('available', 'disabled', 'user_action_required'):
                # Feature IDs are protocol identifiers. Encode them to keep
                # GAction names valid and distinct, including underscores.
                name = 'feature-' + feature.encode().hex()
                self.feature_actions[feature] = name
                self.add_action_handler(name, lambda enabled, f=feature: self.set_feature(f, enabled), state=False)
        for feature, name in self.feature_actions.items():
            cap = win.capabilities.get(feature, {}) if valid else {}
            action = self.lookup_action(name)
            action.set_state(GLib.Variant('b', cap.get('status') in ('available', 'user_action_required')))
            action.set_enabled(bool(valid and win.authorized and path and cap.get('status') in
                ('available', 'disabled', 'user_action_required') and (path, win.generation, feature) not in self.feature_pending))
        groups, sharing = self.desktop_menu_groups(win if valid else None)
        for key, entries in groups.items():
            signature = repr(self.native_menu_shape(entries))
            if self.menu_signatures.get(key) != signature:
                self.menu_signatures[key] = signature
                self.fill_native_menu(self.menu_models[key], entries)
        if not self.indicator: return False
        props = win.devices.get(path, {}) if valid else {}
        connected = bool(valid and win.authorized and props.get('Connected'))
        status = (win.connection_value.get_label() if connected else
                  'Access required' if valid and not win.authorized else 'Disconnected').removesuffix(' connected')
        battery = win.battery_value.get_label() if connected else 'Unavailable'
        if battery != 'Unavailable': status += ' · ' + battery
        phone_name = props.get('Name', 'No paired phone')
        item, separator = self.menu_item, self.menu_separator
        items = [item('phone-name', phone_name), item('status', status)] if self.preferences['show_status'] else []
        items.extend([item('show', 'Open Unity', 'show'),
                      item(str(path) + ':find-phone', 'Stop Ringing' if valid and win.find_state.get('state') == 'ringing' else 'Find Phone', 'find-phone'),
                      item(str(path) + ':send-files', 'Send Files…', 'send-files'), separator('indicator-actions')])
        for key, title, entries in [('file', 'Share', sharing), ('phone', 'Phone', groups['phone']),
                ('media', 'Media and Audio', groups['media']), ('screen', 'Screen Sharing', groups['screen']),
                ('view', 'Open Page', groups['view']), ('settings', 'Settings', groups['settings'])]:
            items.append(item(str(path) + ':group-' + key, title, children=entries))
        items.extend([separator('indicator-quit'), item('quit', 'Quit Unity', 'quit')])
        self.indicator.update(items, phone_name + ' · ' + status)
        return False

    def menu_item(self, key, title, action=None, target=None, children=None):
        props = {'label': title, 'enabled': False}
        if children is not None:
            props['enabled'] = any(child['props'].get('enabled') for child in children)
        elif action:
            command = self.lookup_action(action)
            props['enabled'] = command.get_enabled()
            state = command.get_state()
            if state is not None and state.get_type_string() == 'b':
                props.update({'toggle-type': 'checkmark', 'toggle-state': int(state.unpack())})
            elif state is not None and target is not None:
                props.update({'toggle-type': 'radio', 'toggle-state': int(state.unpack() == target)})
        node = dict(key=key, props=props, action=action, target=target)
        if children is not None: node['children'] = children
        return node

    @staticmethod
    def menu_separator(key):
        return dict(key=key, props={'type': 'separator'})

    def open_wellbeing(self):
        helper = Path(__file__).resolve().parents[2] / "libexec/unity/unityctl"
        try:
            Gio.Subprocess.new([str(helper), "launch-wellbeing"], Gio.SubprocessFlags.NONE)
        except GLib.Error as error:
            self.activate()
            self.main_window().error(str(error))

    def desktop_menu_groups(self, win):
        path = (win.path or '') if win else ''
        def item(title, action=None, target=None, children=None, key=None):
            return self.menu_item(key or path + ':' + (action or title) + ':' + str(target or ''), title, action, target, children)
        def separator(key): return self.menu_separator(path + ':' + key)
        find = 'Stop Ringing' if win and win.find_state.get('state') == 'ringing' else 'Find Phone'
        view = [item(title, 'page-' + page) for page, title in self.PAGE_TITLES.items()]
        sharing = [item('Send Files…', 'send-files'), item('Send a Link…', 'share-link'),
            item('Browse Phone Files', 'browse-files'), item('Open Last Received File', 'open-received-file'),
            item('Photos and Videos', 'page-photos'), item('Notifications', 'page-notifications')]
        files = [item('Open Unity', 'show'), item('Unity WellBeing', 'wellbeing'), *sharing, separator('file-end'),
                 item('Pair a Phone…', 'discover'), item('Refresh', 'refresh'), item('Quit Unity', 'quit')]
        phones = [item(find, 'find-phone'), item('Lock Phone', 'lock-phone'), item('Unlock Phone', 'unlock-phone'), separator('phone-controls')]
        ringer = [item(title, 'ringer-mode', mode) for mode, title in [('normal', 'Ring'), ('vibrate', 'Vibrate'),
                  ('silent', 'Silent'), ('dnd', 'Do Not Disturb'), ('off', 'Turn Off Do Not Disturb')]]
        phones.append(item('Phone Sound', children=ringer))
        hotspot = win.phone_connectivity_state.get('hotspot_enabled') if win else None
        phones.append(item('Mobile Hotspot', children=[
            item('On' if hotspot is True else 'Off' if hotspot is False else 'State unavailable'),
            item('Turn On Hotspot', 'hotspot-on'), item('Turn Off Hotspot', 'hotspot-off')]))
        bluetooth = []
        if win:
            for device in win.phone_connectivity_state.get('devices', []):
                address = device.get('address', '')
                if address not in win.phone_device_rows: continue
                pending = address in win.bluetooth_commands_pending
                bluetooth.append(item(device.get('name') or address, None if pending else 'disconnect-bluetooth',
                    None if pending else address, key=path + ':bluetooth:' + address))
        if bluetooth: phones.append(item('Disconnect Bluetooth Device', children=bluetooth))
        phones.append(item('Refresh Phone Connections', 'refresh-connections'))
        devices = [item(props.get('Name', 'Phone') + (' · Connected' if props.get('Connected') else ' · Disconnected'),
                   'device', device) for device, props in (win.devices.items() if win else [])]
        if devices: phones.extend([separator('phone-select'), item('Selected Phone', children=devices)])
        phones.append(item('Pair a Phone…', 'discover'))
        phones.append(item('Refresh Unity', 'refresh'))
        players = [item(('Laptop' if p.get('origin') == 'desktop' else 'Phone') + ' · ' +
                   (p.get('app_name') or p.get('package') or 'Player'), 'media-player',
                   json.dumps([p.get('origin'), p.get('session', '')])) for p in (win.media_players if win else [])]
        media = [item((win.media_state.get('title') or 'Nothing playing')[:48] if win else 'Nothing playing')]
        if players: media.append(item('Choose Player', children=players))
        media.extend([item('Pause' if win and win.media_state.get('playing') else 'Play', 'media-play-pause'),
                      item('Previous Track', 'media-previous'), item('Next Track', 'media-next'), separator('media-volume')])
        for source, prefix, title in [('phone', 'phone', 'Phone Volume'), ('desktop', 'laptop', 'Laptop Volume')]:
            sound = win.sound_state.get('sound' if source == 'phone' else 'desktop_sound', {}) if win else {}
            media.append(item(title, children=[item(str(sound['volume']) + '%' if sound.get('available') and 'volume' in sound else 'Unavailable'),
                item('Mute', prefix + '-muted'), item('Volume Up (10%)', prefix + '-volume-up'),
                item('Volume Down (10%)', prefix + '-volume-down')]))
        transport = [item(title, 'audio-transport', value) for value, title in
                     [('auto', 'Automatic'), ('lan', 'Wi-Fi / LAN'), ('bluetooth', 'Bluetooth')]]
        media.append(item('Audio Streaming', children=[item('Play Laptop Audio on Phone', 'audio-start', 'desktop'),
            item('Play Phone Audio on Laptop', 'audio-start', 'phone'), item('Stop Audio Streaming', 'audio-stop'),
            separator('audio-connection'), item('Audio Connection', children=transport)]))
        screen = [item('View and Control Phone (scrcpy)', 'mirror-phone')] + [item(title, 'screen-start', mode) for title, mode in [
            ('Share Computer Screen (View Only)', 'view'),
            ('Share and Control Computer', 'control'), ('Use Phone as Extra Display', 'extend'), ('Use Phone as Main Display', 'primary')]]
        screen.extend([item('Stop Screen Sharing', 'stop-screen'),
            item('Turn Laptop Display ' + ('Off' if not win or win.screen_state.get('display_on', True) else 'On'), 'laptop-display'),
            separator('screen-settings'), item('Screen and Input Settings', 'page-remote')])
        features = []
        for feature, cap in sorted(win.capabilities.items() if win else [], key=lambda pair: self.FEATURE_TITLES.get(pair[0], pair[0])):
            if feature in self.feature_actions and cap.get('status') in ('available', 'disabled', 'user_action_required'):
                features.append(item(self.FEATURE_TITLES.get(feature, feature.replace('_', ' ').title()), self.feature_actions[feature]))
        settings = [item('Open Settings', 'page-settings')]
        if features: settings.append(item('Phone Features', children=features))
        settings.extend([item('Appearance', children=[item(title, 'appearance', value) for value, title in
                         [('system', 'Follow System'), ('light', 'Light'), ('dark', 'Dark')]]),
            item('Keep Running When Window Closes', 'keep-running'), item('Show Phone Status in Indicator', 'show-status'),
            item('Firefox Companion', 'firefox-enabled'), separator('settings-pages'),
            item('Connectivity Settings', 'page-connectivity'), item('Audio and Volume Settings', 'page-media'), item('About Unity', 'about')])
        return dict(file=files, phone=phones, media=media, screen=screen, view=view, settings=settings,
                    help=[item('About Unity', 'about')]), sharing

    def fill_native_menu(self, menu, entries):
        menu.remove_all()
        section = Gio.Menu()
        for node in entries:
            if node['props'].get('type') == 'separator':
                if section.get_n_items(): menu.append_section(None, section)
                section = Gio.Menu()
                continue
            if 'children' in node:
                child = Gio.Menu(); self.fill_native_menu(child, node['children'])
                section.append_submenu(node['props']['label'], child)
            else:
                entry = Gio.MenuItem.new(node['props']['label'], 'app.' + node['action'] if node['action'] else None)
                if node['target'] is not None:
                    entry.set_action_and_target_value('app.' + node['action'], GLib.Variant('s', node['target']))
                section.append_item(entry)
        if section.get_n_items(): menu.append_section(None, section)

    @classmethod
    def native_menu_shape(cls, entries):
        # Enabled and checked states are already exported by GAction; changing
        # them must not rebuild an open native menu.
        return [(node['props'].get('label'), node['props'].get('type'), node.get('action'), node.get('target'),
                 cls.native_menu_shape(node.get('children', []))) for node in entries]

    def do_shutdown(self):
        if self.desktop_source is not None:
            GLib.source_remove(self.desktop_source)
            self.desktop_source = None
        if self.indicator:
            self.indicator.close()
        Adw.Application.do_shutdown(self)

    def do_command_line(self, command_line):
        target = command_line.get_options_dict().lookup_value('open-messages', None)
        if target is not None:
            device = target.unpack()
            if len(device) != 32 or any(c not in '0123456789abcdef' for c in device): return 1
            return launch_messages(device)
        for option_name, page in [('open-notifications', 'notifications')]:
            target = command_line.get_options_dict().lookup_value(option_name, None)
            if target is None: continue
            device = target.unpack()
            if len(device) != 32 or any(c not in '0123456789abcdef' for c in device): return 1
            win = next((w for w in self.get_windows() if isinstance(w, Window)), None)
            if not win: win = Window(self)
            win.popup_only = False
            win.popup_device = device
            win.open_page = ('/org/unityconnect/devices/d_' + device, page)
            win.present(); win.changed(ROOT)
            return 0
        self.activate()
        return 0

    def add_file_drop_target(self, app, window):
        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        target.set_gtypes([Gdk.FileList, Gio.File])
        target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        def dropped(target, value, x, y):
            win = next((w for w in self.get_windows() if isinstance(w, Window)), None)
            if win is None:
                return False
            files = value.get_files() if isinstance(value, Gdk.FileList) else [value]
            return win.select_files(files)
        target.connect('drop', dropped)
        window.add_controller(target)


if __name__ == '__main__':
    raise SystemExit(App().run(sys.argv))
