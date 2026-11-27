#!/usr/bin/env python3
"""Paired app suggestions and desktop notification actions on a private bus."""
import json
import time
import unittest
from unittest.mock import patch

from gi.repository import Gio, GLib
import integration as h
import phone_alerts_integration as notifications


class Continuity(notifications.NotificationActions):
    def test_end_to_end(self):
        manager = 'org.unityconnect.Manager1'
        fingerprint = json.loads(self.cli('discover').stdout)['fingerprint']
        legacy = h.CAPS + [{'id': 'lock', 'status': 'available', 'reason': ''}]
        with patch.object(h, 'CAPS', legacy):
            peer = h.Peer(self.port, fingerprint)
            self.cli('pair', h.DEVICE)
            secret = peer.read()['secret']
            peer.close()
            peer = h.Peer(self.port, fingerprint, secret)
        self.addCleanup(peer.close)
        desktop = peer.read()
        self.assertEqual(desktop['type'], 'capabilities')
        self.assertIn('continuity', [item['id'] for item in desktop['capabilities']])

        def read_control():
            message = peer.read()
            while message['type'] == 'capabilities':
                message = peer.read()
            return message

        def flush():
            peer.send({'type': 'ping'})
            self.assertEqual(read_control()['type'], 'pong')

        def report(bus=None):
            self.call(bus or self.bus, h.MANAGER, manager, 'DesktopLocked', '(ss)',
                      ('com.rtosta.zapzap.desktop', 'WhatsApp'))

        with self.assertRaises(GLib.Error):
            report(self.other)
        self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                           'RequestName', GLib.Variant('(su)', ('org.gnome.Shell', 0)), None,
                           Gio.DBusCallFlags.NONE, 2000, None)

        # The shell can report while a legacy phone is connected, but nothing is sent.
        report()
        flush()
        peer.send({'type': 'capabilities', 'capabilities': legacy + [
            {'id': 'continuity', 'status': 'available', 'reason': ''},
        ]})
        flush()
        report()
        message = read_control()
        self.assertEqual((message['type'], message['feature']), ('event', 'continuity'))
        self.assertEqual(set(message['data']), {'id', 'desktop_id', 'name'})
        self.assertEqual(message['data']['desktop_id'], 'com.rtosta.zapzap.desktop')

        def offer(letter, package='com.whatsapp', name='WhatsApp'):
            peer.event('continuity', {'id': letter * 32, 'package': package, 'name': name})

        def popup(count):
            return h.wait_for(lambda: self.notices.items[count - 1] if len(self.notices.items) >= count else None)

        offer('a')
        first = popup(1)
        self.assertEqual(first['title'], 'Continue WhatsApp?')
        self.assertEqual(first['actions'], ['default', 'Continue', 'continue', 'Continue', 'cancel', 'Cancel'])
        self.notices.action(first['id'], 'cancel')
        h.wait_for(lambda: first['id'] in self.notices.closed)
        self.assertFalse(self.launch_log.exists())
        offer('a')
        offer('b', 'test.unknown', 'Unmatched test app')
        offer('c', 'test.counterpart', 'Desktop Counterpart')
        second = popup(2)
        self.assertEqual(second['title'], 'Continue Desktop Counterpart?')
        self.notices.action(second['id'], 'continue', self.other)
        time.sleep(.1)
        self.assertFalse(self.launch_log.exists())
        self.notices.token(second['id'], 'continuity-activation')
        self.notices.action(second['id'], 'continue')
        h.wait_for(lambda: self.launch_log.exists() and self.launch_log.stat().st_size)
        self.assertEqual(json.loads(self.launch_log.read_text()), {'args': ['native'], 'activation': 'continuity-activation'})

        # Browser-generated IDs and the "Web" suffix must use the installed app window,
        # preserving its profile/container rather than opening the default browser.
        installed = self.dir / 'data/applications/org.mozilla.firefox.webapp-opaque.desktop'
        installed.write_text(
            '[Desktop Entry]\nType=Application\nName=WhatsApp Web\n'
            f'Exec={self.dir / "launch-test-app"} -taskbar-tab opaque -new-window '
            'https://web.whatsapp.com/ -profile /test/profile -container 2\nStartupNotify=true\n')
        self.launch_log.unlink()
        offer('d')
        third = popup(3)
        self.notices.token(third['id'], 'webapp-activation')
        self.notices.action(third['id'], 'continue')
        h.wait_for(lambda: self.launch_log.exists() and self.launch_log.stat().st_size)
        self.assertEqual(json.loads(self.launch_log.read_text()), {
            'args': ['-taskbar-tab', 'opaque', '-new-window', 'https://web.whatsapp.com/',
                     '-profile', '/test/profile', '-container', '2'],
            'activation': 'webapp-activation',
        })

        offer('e')
        fourth = popup(4)
        self.cli('feature', h.DEVICE, 'continuity', '--disable')
        h.wait_for(lambda: fourth['id'] in self.notices.closed)
        self.launch_log.unlink()
        self.notices.action(fourth['id'], 'continue')
        report()
        flush()
        self.assertFalse(self.launch_log.exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
