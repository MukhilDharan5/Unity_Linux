#!/usr/bin/env python3
"""Exercise actual GTK input-device controls without a phone or privileged setup."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback

settings = tempfile.TemporaryDirectory(prefix='unity-input-ui-')
os.environ['XDG_CONFIG_HOME'] = settings.name
import gi
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
from gi.repository import Gio, GLib

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('unity', ROOT / 'unity-gtk/unity.py')
unity = importlib.util.module_from_spec(spec); spec.loader.exec_module(unity)


class Client:
    def __init__(self, *_): self.commands = []; self.operations = {}
    def manager(self, *_, **kwargs): pass
    def call(self, path, interface, method, signature='()', args=(), done=None, failed=None):
        if method == 'Execute':
            feature, action, payload = args
            self.commands.append((feature, action, json.loads(payload)))
            op = f'/org/unityconnect/operations/o_{len(self.commands):032x}'
            self.operations[op] = json.dumps({'feature': feature, 'status': 'running', 'progress': 0})
            GLib.idle_add(lambda: (done(op), False)[1])
        elif method == 'GetState' and path in self.operations:
            GLib.idle_add(lambda: (done(self.operations[path]), False)[1])


failures = []
class App(unity.App):
    def __init__(self):
        super().__init__(); self.set_application_id('org.unityconnect.Unity.InputTest')
        self.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    def do_activate(self):
        try:
            win = unity.Window(self, client_factory=Client)
            win.path = '/org/unityconnect/devices/d_' + 'a' * 32
            win.devices[win.path] = {'Connected': True, 'Name': 'Test phone'}
            win.authorized = True
            win.capabilities = {kind: {'status': 'available', 'reason': ''} for kind in ('camera', 'microphone')}
            win.render_capabilities()
            win.camera_facing.set_selected(1)
            win.input_rows['camera'].set_active(True)
            assert win.client.commands[-1] == ('camera', 'start', {'facing': 'front'})
            win.render_phone_inputs({'camera': {'state': 'starting'}})
            assert not win.camera_facing.get_sensitive()
            assert 'Approve' in win.input_rows['camera'].get_subtitle()
            win.input_rows['microphone'].set_active(True)
            assert win.client.commands[-1] == ('microphone', 'start', {})
            count = len(win.client.commands)
            win.render_phone_inputs({'camera': {'state': 'streaming'}, 'microphone': {'state': 'streaming'}})
            assert len(win.client.commands) == count, 'State updates must not trigger capture'
            assert 'Unity Phone Camera' in win.input_rows['camera'].get_subtitle()
            assert 'Unity Phone Microphone' in win.input_rows['microphone'].get_subtitle()
            win.input_rows['camera'].set_active(False)
            assert win.client.commands[-1] == ('camera', 'stop', {})
            assert win.input_rows['microphone'].get_active()
            win.render_phone_inputs({'camera': {'state': 'failed', 'error': 'Camera driver unavailable'}})
            assert 'driver unavailable' in win.input_rows['camera'].get_subtitle()
            win.capabilities['camera']['status'] = 'unsupported'; win.render_capabilities()
            assert not win.input_rows['camera'].get_sensitive()
            assert win.input_rows['microphone'].get_sensitive()
            print('GTK native camera/microphone controls passed', flush=True)
        except Exception:
            failures.append(traceback.format_exc())
        self.quit()


app = App(); app.run([])
if failures:
    print('\n'.join(failures)); sys.exit(1)
