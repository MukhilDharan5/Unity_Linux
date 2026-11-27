#!/usr/bin/env python3
"""Real TLS pin replacement and bidirectional recovery on isolated LAN/BlueZ links."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import unittest

import integration as harness
from integration import DEVICE, Peer, wait_for
from fake_bluez import FakeBlueZ


class ConnectionRecovery(unittest.TestCase):
    cli = harness.Integration.__dict__['cli']
    call = harness.Integration.__dict__['call']
    start_daemon = harness.Integration.__dict__['start_daemon']

    @classmethod
    def setUpClass(cls):
        os.environ['DBUS_SYSTEM_BUS_ADDRESS'] = os.environ['DBUS_SESSION_BUS_ADDRESS']
        cls.bluez = FakeBlueZ()
        harness.Integration.setUpClass.__func__(cls)
        wait_for(lambda: len(cls.bluez.profiles) == 3)

    @classmethod
    def tearDownClass(cls):
        try:
            harness.Integration.tearDownClass.__func__(cls)
        finally:
            cls.bluez.close()

    def snapshot(self, peer, predicate=lambda data: True):
        end = time.monotonic() + 12
        peer.sock.settimeout(12)
        while time.monotonic() < end:
            message = peer.read()
            if message['type'] == 'ping':
                peer.send({'type': 'pong'})
            elif message.get('feature') == '_connection' and predicate(message['data']):
                return message['data']
        self.fail('Connection snapshot did not arrive')

    def acknowledge(self, peer, snapshot):
        peer.event('_connection', {'version': 1, 'kind': 'ack', 'revision': snapshot['revision']})

    def phone_update(self, peer, marker):
        peer.event('_connection', {'version': 1, 'origin': 'phone', 'kind': 'network_changed',
                                  'update_id': marker, 'lan_addresses': ['192.0.2.7', '2001:db8::7']})
        snapshot = self.snapshot(peer, lambda data: data.get('phone_update') == marker)
        self.acknowledge(peer, snapshot)
        return snapshot

    def replace_identity(self):
        directory = self.dir / 'replacement'; directory.mkdir()
        def openssl(*arguments):
            subprocess.run(['openssl', *arguments], check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10)
        key = str(directory / 'key.pem'); cert = str(directory / 'cert.pem')
        openssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                '-days', '365', '-subj', '/CN=unity.local', '-keyout', key, '-out', cert)
        openssl('x509', '-in', cert, '-outform', 'DER', '-out', str(directory / 'cert.der'))
        openssl('pkcs8', '-topk8', '-nocrypt', '-in', key, '-outform', 'DER', '-out', str(directory / 'key.der'))
        certificate = (directory / 'cert.der').read_bytes()
        identity = {'cert': list(certificate), 'key': list((directory / 'key.der').read_bytes())}
        temporary = self.state / 'identity.replacement'
        temporary.write_text(json.dumps(identity)); temporary.chmod(0o600)
        temporary.replace(self.state / 'identity.json')
        return hashlib.sha256(certificate).hexdigest(), identity

    def test_updates_retry_use_either_link_and_authorize_new_tls_identity_without_repairing(self):
        original = json.loads(self.cli('discover').stdout)['fingerprint']
        pending = Peer(self.port, original, connection_info=True)
        self.cli('pair', DEVICE)
        secret = pending.read()['secret']; pending.close()
        lan = Peer(self.port, original, secret, connection_info=True)
        first = self.snapshot(lan)
        # Lost acknowledgements get retried; this does not depend on feature opt-ins.
        repeated = self.snapshot(lan)
        self.assertGreaterEqual(repeated['revision'], first['revision'])
        self.acknowledge(lan, repeated)
        # A stalled LAN handshake can occupy a LAN slot without blocking Bluetooth.
        with ExitStack() as stalled_lan:
            for _ in range(15):
                stalled_lan.enter_context(socket.create_connection(('127.0.0.1', self.port)))
            time.sleep(.2)
            bt = Peer(self.port, original, secret, self.bluez.open(), connection_info=True)
            self.acknowledge(bt, self.snapshot(bt))
        # An unusable recovery packet cannot destroy either authenticated route.
        for peer in (lan, bt):
            peer.event('_connection', {'version': 1, 'origin': 'phone', 'kind': 'network_changed',
                                       'update_id': '0f' * 16, 'lan_addresses': ['invalid address']})
        self.cli('feature', DEVICE, 'connectivity', '--disable')
        self.assertEqual(self.phone_update(bt, '12' * 16)['tls_fingerprint'], original)
        self.assertEqual(self.phone_update(lan, '23' * 16)['tls_fingerprint'], original)
        bt.close()
        self.assertEqual(self.phone_update(lan, '34' * 16)['tls_fingerprint'], original)

        # The old live TLS channel authenticates the new certificate. Private keys
        # and pairing secrets never appear in the public connection snapshot.
        replacement, valid = self.replace_identity()
        changed = self.snapshot(lan, lambda data: data['tls_fingerprint'] == replacement)
        self.assertGreater(changed['revision'], first['revision'])
        self.assertNotIn(secret, json.dumps(changed))
        self.assertNotIn('key', changed)
        self.acknowledge(lan, changed)
        self.assertEqual(json.loads(self.cli('pairing').stdout)['fingerprint'], replacement)
        bt = Peer(self.port, replacement, secret, self.bluez.open(), connection_info=True)
        self.acknowledge(bt, self.snapshot(bt))
        lan.close()
        self.assertEqual(self.phone_update(bt, '56' * 16)['tls_fingerprint'], replacement)

        # An incomplete/mismatched replacement must not take down trusted sessions.
        broken = dict(valid, key=[0] * 32)
        (self.state / 'identity.json').write_text(json.dumps(broken))
        time.sleep(5.2)
        self.assertEqual(json.loads(self.cli('pairing').stdout)['fingerprint'], replacement)
        self.phone_update(bt, '78' * 16)
        (self.state / 'identity.json').write_text(json.dumps(valid))
        bt.close()

        # Persisted revision, certificate lineage and pairing credential survive
        # process restart, so an updated phone can reconnect without manual pairing.
        type(self).daemon.terminate(); type(self).daemon.wait(timeout=8); type(self).log.close()
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0)); type(self).port = probe.getsockname()[1]
        type(self).start_daemon()
        bt = Peer(self.port, replacement, secret, self.bluez.open(), connection_info=True)
        after_restart = self.snapshot(bt)
        self.assertGreater(after_restart['revision'], changed['revision'])
        self.assertEqual(after_restart['ports'], [self.port])
        self.acknowledge(bt, after_restart)
        lan = Peer(after_restart['ports'][0], replacement, secret, connection_info=True)
        after_restart = self.snapshot(lan)
        self.acknowledge(lan, after_restart)
        history = json.loads((self.state / 'connection-metadata.json').read_text())['identities']
        self.assertIn(original, history); self.assertIn(replacement, history)
        self.phone_update(lan, '9a' * 16)
        lan.close(); bt.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
