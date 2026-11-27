#!/usr/bin/env python3
"""Exercise the real Apps widgets and unlock sequencing on an isolated GTK display."""
import importlib.util
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback
import struct
import zlib

if '--broadway' in sys.argv:
    with tempfile.TemporaryDirectory(prefix='unity-apps-ui-') as runtime:
        env = dict(os.environ, XDG_RUNTIME_DIR=runtime, XDG_CONFIG_HOME=runtime, XDG_CACHE_HOME=runtime, XDG_DATA_HOME=runtime,
                   GDK_BACKEND='broadway', BROADWAY_DISPLAY=':27', GSETTINGS_BACKEND='memory', GSK_RENDERER='cairo')
        (Path(runtime) / 'unityctl').symlink_to('/usr/bin/true')
        env['PATH'] = runtime + os.pathsep + env['PATH']
        display = subprocess.Popen(['gtk4-broadwayd', '-a', '127.0.0.1', '-p', '18097', ':27'], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        browser = None
        try:
            for _ in range(100):
                if (Path(runtime) / 'broadway27.socket').exists(): break
                if display.poll() is not None: raise RuntimeError(display.stderr.read().decode())
                time.sleep(.03)
            browser = subprocess.Popen(['/usr/bin/firefox', '-no-remote', '-headless', '-profile',
                str(Path(runtime) / 'browser'), 'http://127.0.0.1:18097/'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            result = subprocess.run([sys.executable, __file__], env=env, timeout=50)
        finally:
            if browser: browser.terminate(); browser.wait(timeout=10)
            display.terminate(); display.wait(timeout=5); display.stderr.close()
        sys.exit(result.returncode)

import gi
for name, version in [('Gtk', '4.0'), ('Adw', '1'), ('Gsk', '4.0')]: gi.require_version(name, version)
from gi.repository import Adw, Gio, GLib, Gtk, Graphene

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('unity', ROOT / 'unity-gtk/unity.py')
unity = importlib.util.module_from_spec(spec); spec.loader.exec_module(unity)
ITEMS = [{'package': 'com.android.settings', 'name': 'Settings'},
         {'package': 'org.example.reader', 'name': 'Reader <test>'}]

def fixture_icon():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    pixels = b''.join(b'\0' + bytes([72, 130, 210, 255]) * 64 for _ in range(64))
    raw = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 64, 64, 8, 6, 0, 0, 0))
    raw += chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')
    return {'mime': 'image/png', 'width': 64, 'height': 64, 'data': base64.b64encode(raw).decode()}


class Client:
    def __init__(self, *_): self.commands = []; self.operations = {}; self.unlock_state = 'unlocked'
    def manager(self, *_, **kwargs): pass
    def call(self, path, interface, method, signature='()', args=(), done=None, failed=None):
        if method == 'Execute':
            feature, action, payload = args
            data = json.loads(payload)
            self.commands.append((feature, action, data))
            op = f'/org/unityconnect/operations/o_{len(self.commands):032x}'
            result = {'apps': ITEMS, 'desktop_modes': {'samsung_dex': {'available': True, 'reason': 'Samsung launcher detected'}}} if feature == 'apps' else {'state': self.unlock_state} if feature == 'unlock' else {}
            if feature == 'apps' and action == 'icon': result = {'package': data['package'], 'icon': fixture_icon()}
            self.operations[op] = json.dumps({'feature': feature, 'status': 'completed', 'progress': 100, 'result': result})
            GLib.idle_add(lambda: (done(op), False)[1])
        elif method == 'GetState' and path in self.operations:
            GLib.idle_add(lambda: (done(self.operations[path]), False)[1])


def drain():
    while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)


failures = []
class App(unity.App):
    def __init__(self):
        super().__init__(); self.set_application_id('org.unityconnect.Unity.AppsTest')
        self.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    def do_activate(self):
        try:
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
            Gtk.Settings.get_default().set_property('gtk-enable-animations', False)
            self.win = win = unity.Window(self, client_factory=Client)
            win.path = '/org/unityconnect/devices/d_' + 'a' * 32
            win.devices[win.path] = {'Connected': True, 'Name': 'Test phone'}
            win.authorized = True
            win.capabilities = {f: {'status': 'available', 'reason': ''} for f in ('apps', 'scrcpy', 'unlock')}
            win.phone_keyring = lambda action, value, done: done(0, 'fixture-pin\n', False)
            win.render_capabilities()
            win.nav.select_row(win.pages['apps']); drain()
            assert len(win.app_rows) == 2
            assert isinstance(win.apps_grid, Gtk.FlowBox)
            assert win.app_rows[1][1].get_child().get_last_child().get_label() == 'Reader <test>', 'App labels must remain plain text'
            assert len(win.app_icon_cache) == 2, 'Phone app icons must be loaded into the grid'
            assert win.app_icon_inflight == 0
            assert win.app_icon_texture({'icon': dict(fixture_icon(), width=4096)}) is None
            assert win.app_icon_texture({'icon': dict(fixture_icon(), data='invalid')}) is None
            win.present(); drain()
            row, _, _ = win.app_rows[1]
            context = next(controller for controller in row.observe_controllers() if isinstance(controller, Gtk.GestureClick))
            assert context.get_button() == 3
            launcher = unity.PhoneAppLauncher('a' * 32, 'org.example.reader')
            before = len(win.client.commands)
            for pinned, label in ((True, 'Pin to laptop apps'), (False, 'Unpin from laptop apps')):
                context.emit('pressed', 1, 10, 10)
                menu = win.app_context_menu
                assert menu.get_child().get_label() == label
                menu.get_child().emit('clicked'); drain()
                assert launcher.is_pinned() == pinned
                assert launcher.icon.read_bytes() == base64.b64decode(fixture_icon()['data'])
                assert len(win.client.commands) == before, 'Pinning must not open a phone app'
            win.apps_search.set_text('reader'); win.filter_apps()
            assert not win.app_rows[0][0].get_visible() and win.app_rows[1][0].get_visible()
            win.apps_search.set_text('missing'); win.filter_apps(); assert win.apps_empty.get_visible()
            win.apps_search.set_text(''); win.filter_apps()
            win.apps_screen_off.set_active(True)
            assert self.preferences['apps_screen_off'] is True
            win.app_rows[0][1].emit('clicked'); drain()
            assert win.client.commands[-2] == ('unlock', 'unlock', {'credential': 'fixture-pin'})
            assert win.client.commands[-1] == ('scrcpy', 'start', {'control': True, 'app': 'com.android.settings', 'resizable': True, 'screen_off': True})
            assert not win.app_rows[0][1].get_sensitive()
            win.render_scrcpy({'state': 'streaming', 'app': 'com.android.settings', 'screen_off': True})
            assert 'app window' in win.apps_status.get_label()
            assert not win.app_rows[0][1].get_sensitive()
            assert win.app_rows[1][1].get_sensitive(), 'Another app must remain launchable while the first is open'
            win.start_phone_app('org.example.reader'); drain()
            assert win.client.commands[-1][2]['app'] == 'org.example.reader'
            win.render_scrcpy({'state': 'streaming', 'sessions': [
                {'state': 'streaming', 'app': 'com.android.settings'},
                {'state': 'streaming', 'app': 'org.example.reader'}]})
            assert '2 app windows' in win.apps_status.get_label()
            assert all(not button.get_sensitive() for _, button, _ in win.app_rows)
            win.render_scrcpy({'state':'streaming', 'sessions':[
                {'state':'streaming','app':f'org.example.other{number}'} for number in range(4)]})
            assert win.app_rows[1][1].get_sensitive(), 'The fifth app must remain launchable'
            win.start_phone_app('org.example.reader'); drain()
            assert win.client.commands[-1][2]['app'] == 'org.example.reader'
            win.apps_stop.emit('clicked'); drain(); assert win.client.commands[-1] == ('scrcpy', 'stop', {})
            win.render_scrcpy({})
            win.desktop_start.emit('clicked'); drain()
            assert win.client.commands[-1] == ('scrcpy', 'start', {'control': True, 'desktop': True, 'desktop_mode': 'android', 'resizable': True, 'screen_off': True})
            win.render_scrcpy({}); win.samsung_desktop_start.emit('clicked'); drain()
            assert win.client.commands[-1] == ('scrcpy', 'start', {'control': True, 'desktop': True, 'desktop_mode': 'samsung_dex', 'resizable': True, 'screen_off': True})
            win.render_scrcpy({'state': 'streaming', 'desktop': True, 'resizable': True})
            assert 'Phone desktop open' in win.apps_status.get_label()
            assert not win.desktop_quick.get_sensitive()
            win.render_scrcpy({}); win.client.unlock_state = 'credential_required'
            before = len(win.client.commands)
            win.start_phone_app('org.example.reader'); drain()
            assert len(win.client.commands) == before + 1 and win.client.commands[-1][0] == 'unlock'
            assert 'still locked' in win.apps_status.get_label()
            # A delayed unlock response cannot launch on a newly selected device.
            replies = []; win.unlock_phone = lambda done=None: replies.append(done)
            win.start_phone_app('org.example.reader')
            win.path = '/org/unityconnect/devices/d_' + 'b' * 32
            win.devices[win.path] = {'Connected': True, 'Name': 'Other phone'}
            before = len(win.client.commands); replies.pop()({'state': 'unlocked'})
            assert len(win.client.commands) == before
            assert not win.app_rows
            win.load_apps(); drain(); assert len(win.app_rows) == 2
            win.capabilities['apps']['status'] = 'disabled'; win.render_capabilities()
            assert not win.app_rows and not win.apps_refresh.get_sensitive()
            win.capabilities['apps']['status'] = 'available'; win.render_capabilities(); drain()
            win.present()
            GLib.timeout_add(1200, self.capture)
        except Exception:
            failures.append(traceback.format_exc()); self.quit()
    def capture(self):
        try:
            win = self.win
            win.get_child().allocate(win.get_width(), win.get_height(), -1, None)
            snapshot = Gtk.Snapshot()
            Gtk.WidgetPaintable.new(win).snapshot(snapshot, win.get_width(), win.get_height())
            node = snapshot.to_node()
            if node is None:
                snapshot = Gtk.Snapshot(); win.snapshot_child(win.get_child(), snapshot)
                node = snapshot.to_node()
            if node is None and getattr(self, 'capture_retries', 0) < 10:
                self.capture_retries = getattr(self, 'capture_retries', 0) + 1
                win.queue_draw(); GLib.timeout_add(150, self.capture)
                return False
            assert node is not None, 'GTK window did not produce a render node'
            texture = win.get_renderer().render_texture(node, Graphene.Rect().init(0, 0, win.get_width(), win.get_height()))
            narrow = getattr(self, 'narrow', False)
            texture.save_to_png('/tmp/unity-apps-narrow.png' if narrow else '/tmp/unity-apps-wide.png')
            if not narrow:
                self.narrow = True
                # A fresh narrow window avoids Broadway's stale resize frame cache.
                small = unity.Window(self, client_factory=Client)
                small.path = win.path; small.devices = win.devices; small.authorized = True
                small.capabilities = win.capabilities
                small.set_default_size(420, 740)
                small.render_capabilities(); small.nav.select_row(small.pages['apps'])
                self.win = small; win.set_visible(False); small.present()
                GLib.timeout_add(900, self.capture)
                return False
            assert win.split.get_collapsed(), 'Apps must fit the narrow navigation layout'
            bounds = win.content_toolbar.compute_bounds(win)[1]
            assert bounds.get_x() < 1 and bounds.get_width() <= win.get_width(), 'Narrow content must stay within the window'
            win.render({}); assert not win.app_rows
            print('Apps grid: icons, search, pin/unpin, screen-off preference, unlock ordering and disconnect clearing passed', flush=True)
        except Exception: failures.append(traceback.format_exc())
        self.quit(); return False


app = App(); app.run([])
if failures: print('\n'.join(failures)); sys.exit(1)
