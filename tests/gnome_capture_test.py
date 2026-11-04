#!/usr/bin/env python3
"""Native GNOME capture contracts on a private D-Bus, with the real JPEG encoder."""
import importlib.util
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch

import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gio, GLib, Gst

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('capture', ROOT / 'unity-screen/screen-capture.py')
capture = importlib.util.module_from_spec(spec); spec.loader.exec_module(capture)
SCREEN, REMOTE = capture.MUTTER_SCREEN, capture.MUTTER_REMOTE
SCREEN_PATH, REMOTE_PATH = '/org/gnome/Mutter/ScreenCast', '/org/gnome/Mutter/RemoteDesktop'
SESSION, INPUT, STREAM = SCREEN_PATH + '/Session/test', REMOTE_PATH + '/Session/test', SCREEN_PATH + '/Stream/test'

XML = f'''<node>
<interface name="{SCREEN}"><method name="CreateSession"><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method></interface>
<interface name="{REMOTE}"><method name="CreateSession"><arg type="o" direction="out"/></method></interface>
<interface name="{SCREEN}.Session">
 <method name="RecordMonitor"><arg type="s" direction="in"/><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
 <method name="RecordVirtual"><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
 <method name="Start"/><method name="Stop"/><signal name="Closed"/>
</interface>
<interface name="{REMOTE}.Session">
 <property name="SessionId" type="s" access="read"/><method name="Start"/><method name="Stop"/><signal name="Closed"/>
 <method name="NotifyPointerMotionAbsolute"><arg type="s" direction="in"/><arg type="d" direction="in"/><arg type="d" direction="in"/></method>
 <method name="NotifyPointerButton"><arg type="i" direction="in"/><arg type="b" direction="in"/></method>
 <method name="NotifyKeyboardKeysym"><arg type="u" direction="in"/><arg type="b" direction="in"/></method>
 <method name="NotifyPointerAxis"><arg type="d" direction="in"/><arg type="d" direction="in"/><arg type="u" direction="in"/></method>
</interface>
<interface name="{SCREEN}.Stream"><property name="Parameters" type="a{{sv}}" access="read"/>
 <signal name="PipeWireStreamAdded"><arg type="u"/></signal></interface>
<interface name="org.freedesktop.impl.portal.PermissionStore">
 <method name="GetPermission"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="out"/></method>
 <method name="SetPermission"><arg type="s" direction="in"/><arg type="b" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="in"/></method>
</interface></node>'''
BASELINE = [{'name': 'eDP-1', 'type': 7, 'enabled': True, 'primary': True, 'currentModeId': 'native',
    'modes': [{'id': 'native', 'size': {'width': 1920, 'height': 1080}}]}]


class GnomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ready = threading.Event(); cls.calls = []; cls.allowed = False; cls.fail = False; cls.virtual = False
        def server():
            context = GLib.MainContext.new(); context.push_thread_default()
            cls.loop = GLib.MainLoop(context=context)
            cls.bus = Gio.DBusConnection.new_for_address_sync(os.environ['DBUS_SESSION_BUS_ADDRESS'],
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
            for name in (SCREEN, REMOTE, capture.PORTAL, 'org.freedesktop.impl.portal.PermissionStore'):
                cls.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                    'RequestName', GLib.Variant('(su)', (name, 0)), None, Gio.DBusCallFlags.NONE, 1000, None)
            def method(bus, sender, path, interface, name, parameters, invocation):
                values = parameters.unpack(); cls.calls.append((interface, name, values))
                if name == 'GetPermission':
                    invocation.return_value(GLib.Variant('(as)', (['yes'] if cls.allowed else [],))); return
                if name == 'SetPermission': cls.allowed = values[-1] == ['yes']
                if cls.fail and name == 'RecordVirtual':
                    invocation.return_dbus_error('org.freedesktop.DBus.Error.Failed', 'Virtual monitor unavailable'); return
                if name == 'CreateSession':
                    invocation.return_value(GLib.Variant('(o)', (INPUT if interface == REMOTE else SESSION,))); return
                if name.startswith('Record'):
                    cls.virtual = name == 'RecordVirtual'
                    invocation.return_value(GLib.Variant('(o)', (STREAM,))); return
                invocation.return_value(GLib.Variant('()', ()))
                if name == 'Start':
                    bus.emit_signal(sender, STREAM, SCREEN + '.Stream', 'PipeWireStreamAdded', GLib.Variant('(u)', (42,)))
            def prop(bus, sender, path, interface, name):
                if name == 'SessionId': return GLib.Variant('s', 'linked-session')
                return GLib.Variant('a{sv}', {} if cls.virtual else {'size': GLib.Variant('(ii)', (960, 540))})
            paths = [SCREEN_PATH, REMOTE_PATH, SESSION, INPUT, STREAM, '/org/freedesktop/impl/portal/PermissionStore']
            for path, interface in zip(paths, Gio.DBusNodeInfo.new_for_xml(XML).interfaces):
                cls.bus.register_object(path, interface, method, prop, None)
            cls.ready.set(); cls.loop.run(); cls.bus.close_sync(None); context.pop_thread_default()
        cls.thread = threading.Thread(target=server, daemon=True); cls.thread.start()
        assert cls.ready.wait(5)

    @classmethod
    def tearDownClass(cls): cls.loop.quit(); cls.thread.join(3)

    def setUp(self): type(self).allowed = True; type(self).fail = False; self.calls.clear()

    def run_capture(self, control=True, virtual=False, extended=False, inputs=False):
        reports, frames, guards = [], bytearray(), []
        with tempfile.TemporaryDirectory() as directory:
            instance = capture.Capture(control, Path(directory), virtual, extended)
            class Guard:
                state = {'display_available': True, 'display_on': True, 'logical_size': [1536, 864]}
                def __init__(self, path, output, extended_display=False):
                    self.output = output; self.extended = extended_display; guards.append(self)
                def close(self): pass
            parse = Gst.parse_launch
            def pipeline(description):
                source, rest = description.split(' ! ', 1)
                self.assertIn('path=42', source); self.assertNotIn('fd=', source)
                return parse('videotestsrc is-live=true ! ' + rest)
            def finish():
                if inputs:
                    for seq, data in enumerate([{'kind': 'motion', 'x': .5, 'y': .5},
                            {'kind': 'pointer', 'x': .5, 'y': .5, 'pressed': True},
                            {'kind': 'text', 'text': 'A'}, {'kind': 'scroll', 'dx': 0., 'dy': 20.}], 1):
                        instance.control_command({'id': 'a' * 32, 'action': 'input', 'data': dict(data, seq=seq)})
                instance.cancel(); return False
            def output(fd, data): frames.extend(data); GLib.idle_add(finish); return len(data)
            try:
                with patch.object(capture, 'output_config', side_effect=[BASELINE, BASELINE + [{'name': 'Meta-0', 'enabled': True}]]), \
                        patch.object(capture, 'GuardClient', Guard), patch.object(Gst, 'parse_launch', pipeline), \
                        patch.object(os, 'write', output), patch.object(instance, 'report', reports.append):
                    instance.run()
                if virtual or extended: self.assertEqual(guards[0].output, 'Meta-0')
            finally: instance.close()
        length, = struct.unpack('>I', frames[:4]); self.assertLessEqual(length, 262144)
        self.assertEqual(frames[4:6], b'\xff\xd8'); self.assertEqual(frames[length+2:length+4], b'\xff\xd9')
        self.assertFalse(any(v.get('ok') is False for v in reports), reports)
        return reports

    def test_explicit_grant_required_and_revocation_disables_native_capture(self):
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.assertTrue(capture.gnome_unattended(bus))
        self.assertIn(('org.freedesktop.impl.portal.PermissionStore', 'GetPermission',
            ('unity-authorized', 'gnome-screen-sharing', capture.APP_ID)), self.calls)
        type(self).allowed = False; self.assertFalse(capture.gnome_unattended(bus))

    def test_monitor_capture_and_native_input_signatures_release_held_buttons(self):
        self.run_capture(inputs=True)
        self.assertIn((SCREEN + '.Session', 'RecordMonitor', ('eDP-1', {'cursor-mode': 1})), self.calls)
        self.assertIn((SCREEN, 'CreateSession', ({'remote-desktop-session-id': 'linked-session'},)), self.calls)
        self.assertIn((REMOTE + '.Session', 'NotifyPointerMotionAbsolute', (STREAM, 480., 270.)), self.calls)
        self.assertIn((REMOTE + '.Session', 'NotifyPointerButton', (272, False)), self.calls)
        self.assertIn((REMOTE + '.Session', 'NotifyPointerAxis', (0., 20., 0)), self.calls)
        self.assertIn((REMOTE + '.Session', 'NotifyKeyboardKeysym', (65, False)), self.calls)
        self.assertIn((REMOTE + '.Session', 'Stop', ()), self.calls)

    def test_primary_display_waits_for_frame_and_guard_before_panel_can_switch_off(self):
        reports = self.run_capture(virtual=True)
        self.assertFalse(reports[0]['display_available'])
        self.assertTrue(any(v.get('display_available') for v in reports[1:]))
        self.assertTrue(all(v.get('display_on', True) for v in reports))
        self.assertIn((SCREEN + '.Session', 'RecordVirtual', ({'cursor-mode': 1},)), self.calls)

    def test_view_only_extended_display_needs_no_remote_input_session(self):
        self.run_capture(control=False, extended=True)
        self.assertFalse(any(interface == REMOTE for interface, _, _ in self.calls))
        self.assertIn((SCREEN + '.Session', 'Start', ()), self.calls)

    def test_native_start_failure_closes_both_sessions_without_a_portal_prompt(self):
        type(self).fail = True
        instance = capture.Capture(True, Path('/tmp'), True)
        try:
            with patch.object(capture, 'output_config', return_value=BASELINE):
                with self.assertRaisesRegex(GLib.Error, 'Virtual monitor unavailable'): instance.run()
        finally: instance.close()
        self.assertIsNone(instance.guard); self.assertIsNone(instance.pipeline)
        self.assertIn((REMOTE + '.Session', 'Stop', ()), self.calls)
        self.assertIn((SCREEN + '.Session', 'Stop', ()), self.calls)

    def test_setup_enable_and_disable_are_scoped_to_unity_on_gnome(self):
        spec = importlib.util.spec_from_file_location('setup', ROOT / 'scripts/setup-screen-sharing.py')
        setup = importlib.util.module_from_spec(spec); spec.loader.exec_module(setup)
        with patch.object(Gio.DesktopAppInfo, 'new', return_value=object()):
            with patch('sys.argv', ['setup-screen-sharing.py']): setup.main()
            self.assertTrue(capture.gnome_unattended(Gio.bus_get_sync(Gio.BusType.SESSION, None)))
            with patch('sys.argv', ['setup-screen-sharing.py', '--disable']): setup.main()
            self.assertFalse(capture.gnome_unattended(Gio.bus_get_sync(Gio.BusType.SESSION, None)))
        self.assertIn(('org.freedesktop.impl.portal.PermissionStore', 'SetPermission',
            ('unity-authorized', True, 'gnome-screen-sharing', capture.APP_ID, ['no'])), self.calls)


if __name__ == '__main__': unittest.main(verbosity=2)
