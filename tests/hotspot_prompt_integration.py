#!/usr/bin/env python3
"""Exercise real TLS/RFCOMM routing with isolated NetworkManager and notifications."""
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from gi.repository import Gio, GLib
from fake_bluez import FakeBlueZ
import integration as h


class FakeNetworkManager:
    BUS = 'org.freedesktop.NetworkManager'
    PATH = '/org/freedesktop/NetworkManager'
    XML = f'''<node><interface name="{BUS}">
      <property name="State" type="u" access="read"/>
      <property name="ConnectivityCheckEnabled" type="b" access="read"/>
      <method name="CheckConnectivity"><arg type="u" direction="out"/></method>
      <signal name="StateChanged"><arg type="u"/></signal>
    </interface></node>'''

    def __init__(self):
        self.state = 10
        self.reads = {10: 0, 20: 0, 40: 0, 60: 0, 70: 0}
        self.check_result = None
        self.bus = Gio.DBusConnection.new_for_address_sync(os.environ['DBUS_SESSION_BUS_ADDRESS'],
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'RequestName', GLib.Variant('(su)', (self.BUS, 0)), None, Gio.DBusCallFlags.NONE, 5000, None)
        self.registration = self.bus.register_object(self.PATH, Gio.DBusNodeInfo.new_for_xml(self.XML).interfaces[0],
            self.check_connectivity, self.read_property, None)
        self.loop = GLib.MainLoop()
        self.thread = threading.Thread(target=self.loop.run, daemon=True)
        self.thread.start()

    def read_property(self, _bus, _sender, _path, _interface, name):
        if name == 'ConnectivityCheckEnabled':
            return GLib.Variant('b', True)
        state = self.state
        self.reads[state] += 1
        return GLib.Variant('u', state)

    def check_connectivity(self, _bus, _sender, _path, _interface, _method, _args, invocation):
        if self.check_result is not None:
            self.announce_state(self.check_result)
            self.check_result = None
        invocation.return_value(GLib.Variant('(u)', (4 if self.state == 70 else 3,)))

    def announce_state(self, state):
        self.state = state
        self.bus.emit_signal(None, self.PATH, self.BUS, 'StateChanged', GLib.Variant('(u)', (state,)))
        self.bus.flush_sync(None)

    def change(self, state):
        count = self.reads[state]
        self.announce_state(state)
        h.wait_for(lambda: self.reads[state] > count)

    def close(self):
        self.bus.unregister_object(self.registration)
        self.bus.close_sync(None)
        self.loop.quit()
        self.thread.join(2)


class HotspotPrompt(h.Integration):
    @classmethod
    def setUpClass(cls):
        cls.nm = FakeNetworkManager()
        cls.bluez = FakeBlueZ()
        cls.addClassCleanup(cls.nm.close)
        cls.addClassCleanup(cls.bluez.close)
        with patch.dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=os.environ['DBUS_SESSION_BUS_ADDRESS']):
            super().setUpClass()
        h.wait_for(lambda: len(cls.bluez.profiles) == 3)
        h.wait_for(lambda: cls.nm.reads[10] > 0)

    def test_end_to_end(self):
        fingerprint = json.loads(self.cli('discover').stdout)['fingerprint']
        features = ('samsung_routines', 'phone_connectivity')
        caps = [cap for cap in h.CAPS if cap['id'] not in features]
        caps.extend({'id': feature, 'status': 'available', 'reason': ''} for feature in features)
        with patch.object(h, 'CAPS', caps):
            peer = h.Peer(self.port, fingerprint)
            self.cli('pair', h.DEVICE)
            secret = peer.read()['secret']
            peer.close()
            lan = h.Peer(self.port, fingerprint, secret)
        self.addCleanup(lan.close)

        def popup(count, timeout=8):
            return h.wait_for(lambda: self.notices.items[count - 1] if len(self.notices.items) >= count else None, timeout=timeout)

        def heartbeat(peer):
            peer.send({'type': 'ping'})
            while True:
                message = peer.read()
                if message['type'] == 'ping':
                    peer.send({'type': 'pong'})
                else:
                    self.assertEqual(message['type'], 'pong')
                    return

        def loss():
            self.nm.change(70)
            self.nm.change(60)

        # The daemon starts offline. LAN alone cannot send a hotspot request.
        time.sleep(2.2)
        self.assertEqual(self.notices.items, [])
        with patch.object(h, 'CAPS', caps):
            bt = h.Peer(self.port, fingerprint, secret, self.bluez.open())
        self.addCleanup(bt.close)
        first = popup(1)
        self.assertEqual(first['title'], 'Laptop has no internet')
        self.assertIn('Integration peer', first['body'])
        self.assertEqual(first['actions'], ['turn-on', 'Turn On Hotspot', 'cancel', 'Cancel'])
        self.notices.action(first['id'], 'turn-on', bus=self.other)
        heartbeat(bt)
        self.notices.action(first['id'], 'cancel')
        h.wait_for(lambda: first['id'] in self.notices.closed)
        heartbeat(bt)
        heartbeat(lan)
        time.sleep(2.2)
        self.assertEqual(len(self.notices.items), 1)

        # The Wi-Fi stays up and NetworkManager's cached state is still online.
        # Only Unity's automatic recheck will discover that the internet is gone.
        self.nm.change(70)
        self.nm.check_result = 60
        second = popup(2, timeout=25)
        self.notices.action(second['id'], 'turn-on')
        command = bt.read()
        while command['type'] == 'ping':
            bt.send({'type': 'pong'})
            command = bt.read()
        self.assertEqual((command['type'], command['feature'], command['action'], command['data']),
                         ('command', 'samsung_routines', 'hotspot_on', {}))
        bt.send({'type': 'result', 'id': command['id'], 'ok': True,
                 'data': {'state': 'trigger_sent', 'confirmed': False}, 'error': ''})
        heartbeat(lan)

        def handset_hotspot(enabled):
            bt.event('phone_connectivity', {'hotspot_enabled': enabled, 'bluetooth_enabled': True,
                'bluetooth_status': 'available', 'complete': True, 'reason': '', 'devices': []})
            h.wait_for(lambda: json.loads(self.cli('status', h.DEVICE).stdout)['state']
                .get('phone_connectivity', {}).get('hotspot_enabled') is enabled)

        handset_hotspot(True)
        loss()
        time.sleep(2.2)
        self.assertEqual(len(self.notices.items), 2)
        handset_hotspot(False)
        third = popup(3)
        self.nm.change(40)
        self.assertNotIn(third['id'], self.notices.closed)
        self.nm.change(70)
        h.wait_for(lambda: third['id'] in self.notices.closed)
        self.notices.action(third['id'], 'turn-on')
        heartbeat(bt)
        heartbeat(lan)

        loss()
        fourth = popup(4)
        self.bluez.disconnect()
        bt.close()
        h.wait_for(lambda: fourth['id'] in self.notices.closed)
        self.notices.action(fourth['id'], 'turn-on')
        heartbeat(lan)


if __name__ == '__main__':
    unittest.main(verbosity=2)
