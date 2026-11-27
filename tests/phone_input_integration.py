#!/usr/bin/env python3
"""Paired TLS -> actual isolated PipeWire microphone, with no host audio changes."""
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import struct
import subprocess
import time
import unittest

from gi.repository import Gio, GLib
import integration as harness


@unittest.skipUnless(all(shutil.which(tool) for tool in ('pipewire', 'pipewire-pulse', 'wireplumber', 'pactl', 'parec')), 'PipeWire test tools required')
class PhoneInputIntegration(unittest.TestCase):
    cli = harness.Integration.__dict__['cli']
    call = harness.Integration.__dict__['call']

    @classmethod
    def setUpClass(cls):
        harness.CAPS.extend({'id': feature, 'status': 'user_action_required', 'reason': 'Approve on phone'} for feature in ('camera', 'microphone'))
        harness.Integration.setUpClass.__func__(cls)

    @classmethod
    def start_daemon(cls):
        if not hasattr(cls, 'sound_env'):
            runtime = cls.dir / 'sound'; runtime.mkdir(mode=0o700)
            cls.sound_env = dict(os.environ, XDG_RUNTIME_DIR=str(runtime), PIPEWIRE_RUNTIME_DIR=str(runtime),
                                 PULSE_SERVER='unix:' + str(runtime / 'pulse/native'), GIO_USE_VFS='local',
                                 XDG_CONFIG_HOME=str(cls.dir / 'config'), XDG_STATE_HOME=str(cls.dir / 'user-state'),
                                 XDG_DATA_HOME=str(cls.dir / 'data'))
            # Private audio servers must not register Bluetooth profiles or
            # restore mixer volumes on the laptop's physical ALSA devices.
            config = cls.dir / 'config/wireplumber/wireplumber.conf.d/90-test-isolation.conf'
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text('wireplumber.profiles = { main = {\n'
                '  monitor.alsa = disabled\n  monitor.bluez = disabled\n'
                '  monitor.alsa-midi = disabled\n  monitor.bluez-midi = disabled\n'
                '  monitor.v4l2 = disabled\n  monitor.libcamera = disabled\n} }\n')
            cls.sound_logs = []; cls.sound_processes = []
            for tool in ('pipewire', 'pipewire-pulse', 'wireplumber'):
                log = open(cls.dir / (tool + '.log'), 'w'); cls.sound_logs.append(log)
                cls.sound_processes.append(subprocess.Popen([tool], env=cls.sound_env, stdout=log, stderr=log))
            harness.wait_for(lambda: cls.pulse('info', check=False).returncode == 0)
        cls.log = open(cls.dir / 'daemon.log', 'a')
        cls.daemon = subprocess.Popen([cls.bin / 'unityd', '--state-dir', cls.state, '--bind', '127.0.0.1', '--port', str(cls.port)],
                                     env=cls.sound_env, stdout=cls.log, stderr=cls.log)
        # Probe the bus itself before invoking a client, to prevent activation
        # of a separately installed daemon in this private session.
        harness.wait_for(lambda: 'org.unityconnect' in cls.bus.call_sync('org.freedesktop.DBus',
            '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'ListNames', None, None,
            Gio.DBusCallFlags.NONE, 1000, None).unpack()[0])
        harness.wait_for(lambda: cls.cli('diagnose', check=False).returncode == 0)
        def listening():
            with socket.socket() as probe:
                return probe.connect_ex(('127.0.0.1', cls.port)) == 0
        harness.wait_for(listening)

    @classmethod
    def pulse(cls, *args, check=True):
        return subprocess.run(['pactl', *args], env=cls.sound_env, text=True, capture_output=True, check=check, timeout=5)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.daemon.terminate(); cls.daemon.wait(timeout=15); cls.log.close()
            for process in reversed(cls.sound_processes):
                process.terminate(); process.wait(timeout=5)
            for log in cls.sound_logs: log.close()
        finally:
            for bus in (cls.bus, cls.other):
                if not bus.is_closed(): bus.close_sync(None)
            cls.temp.cleanup(); cls.notices.close()

    def execute(self, feature='microphone', action='start', data=None):
        return self.call(self.bus, self.path, 'org.unityconnect.Device1', 'Execute', '(sss)', (feature, action, json.dumps(data or {})))

    def operation(self, op):
        return json.loads(self.call(self.bus, op, 'org.unityconnect.Operation1', 'GetState'))

    def input_state(self, feature='microphone'):
        return json.loads(self.cli('status', harness.DEVICE).stdout)['state'].get(feature, {})

    def source(self):
        return next((s for s in json.loads(self.pulse('--format=json', 'list', 'sources').stdout)
                     if s['name'] == 'unity_phone_microphone'), None)

    def assert_idle_source(self, index):
        self.assertEqual(self.source()['index'], index, 'Apps must retain the same selectable microphone between sessions')
        recorder = subprocess.Popen(['parec', '--raw', '--format=s16le', '--rate=48000', '--channels=1',
                                     '--latency-msec=10', '--device=unity_phone_microphone'],
                                    env=self.sound_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            time.sleep(.3)
        finally:
            recorder.terminate()
        data, _ = recorder.communicate(timeout=5)
        self.assertGreater(len(data), 960, 'The idle microphone must deliver silence to native recording apps')
        self.assertEqual(set(data[-960:]), {0}, 'Stopping sharing must remove phone audio')

    def tearDown(self):
        if self._outcome.result.errors or self._outcome.result.failures:
            print('Input state:', self.input_state())
            print('Short modules:', self.pulse('list', 'short', 'modules').stdout)
            print('Daemon:', (self.dir / 'daemon.log').read_text())

    def command(self, feature='microphone'):
        while True:
            message = self.peer.read()
            if message['type'] == 'ping': self.peer.send({'type': 'pong'})
            if message.get('feature') == feature and message.get('action') == 'start': return message

    def stream(self, token, feature='microphone', device=harness.DEVICE):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
        raw = socket.create_connection(('127.0.0.1', self.port)); raw.settimeout(5)
        stream = context.wrap_socket(raw, server_hostname='unity.local')
        message = json.dumps({'type': 'input_hello', 'version': 1, 'device_id': device, 'feature': feature, 'token': token}).encode()
        stream.sendall(struct.pack('>I', len(message)) + message)
        return stream

    @staticmethod
    def closed(stream):
        try: return stream.recv(1) == b''
        except (ConnectionError, ssl.SSLError): return True

    def ready(self, stream):
        header = stream.recv(4)
        self.assertEqual(len(header), 4)
        size, = struct.unpack('>I', header)
        self.assertEqual(json.loads(stream.recv(size)), {'type': 'ready'})

    def test_native_source_packets_authorization_cancel_and_crash_cleanup(self):
        fingerprint = json.loads(self.cli('discover').stdout)['fingerprint']
        peer = harness.Peer(self.port, fingerprint)
        self.cli('pair', harness.DEVICE); secret = peer.read()['secret']; peer.close()
        self.peer = harness.Peer(self.port, fingerprint, secret)
        self.path = '/org/unityconnect/devices/d_' + harness.DEVICE
        name = self.call(self.bus, harness.MANAGER, 'org.unityconnect.Manager1', 'RequestAccess', '(sas)', ('Phone input test', ['read', 'control']))
        self.cli('authorize', name)
        source_index = self.source()['index']
        self.assert_idle_source(source_index)
        # Existing output/input choices must survive creating and cleaning up
        # Unity's private feeder modules.
        self.pulse('load-module', 'module-null-sink', 'sink_name=baseline_output')
        self.pulse('load-module', 'module-remap-source', 'master=baseline_output.monitor', 'source_name=baseline_input')
        self.pulse('set-default-sink', 'baseline_output'); self.pulse('set-default-source', 'baseline_input')
        with self.assertRaises(GLib.Error): self.execute(data={'device': '/dev/video0'})
        op = self.execute(); command = self.command(); token = command['data']['token']
        source = self.source()
        self.assertEqual(source['description'], 'Unity Phone Microphone')
        self.assertEqual(self.pulse('get-default-sink').stdout.strip(), 'baseline_output')
        self.assertEqual(self.pulse('get-default-source').stdout.strip(), 'baseline_input')
        self.assertEqual(self.operation(op)['status'], 'running', 'No capture success before data arrives')
        self.peer.send({'type': 'capabilities', 'capabilities': harness.CAPS})
        time.sleep(.1)
        self.assertIsNotNone(self.source(), 'A fresh permission-required approval must survive capability refresh')
        for kwargs in ({'token': '00' * 32}, {'token': token, 'feature': 'camera'}, {'token': token, 'device': 'ff' * 16}):
            with self.stream(**kwargs) as invalid: self.assertTrue(self.closed(invalid))
        stream = self.stream(token); self.addCleanup(stream.close); self.ready(stream)
        with self.stream(token) as replay: self.assertTrue(self.closed(replay))
        recorded = self.dir / 'recorded.pcm'
        with recorded.open('wb') as output:
            recorder = subprocess.Popen(['parec', '--raw', '--format=s16le', '--rate=48000', '--channels=1', '--latency-msec=10', '--device=unity_phone_microphone'],
                                        env=self.sound_env, stdout=output, stderr=subprocess.DEVNULL)
            try:
                for sequence in range(100):
                    stream.sendall(struct.pack('>Q', sequence) + struct.pack('<h', 1200) * 480)
                    time.sleep(.01)
                harness.wait_for(lambda: recorded.stat().st_size > 5000)
            finally: recorder.terminate(); recorder.wait(timeout=5)
        data = recorded.read_bytes(); samples = struct.unpack('<' + 'h' * (len(data) // 2), data[:len(data) // 2 * 2])
        self.assertGreater(max(samples), 1000, 'Phone PCM must reach a native recording app')
        self.assertEqual(self.operation(op)['status'], 'completed')
        # Repeated sequence is rejected, while the same native source goes idle.
        stream.sendall(struct.pack('>Q', 99) + bytes(960))
        harness.wait_for(lambda: self.input_state().get('state') == 'failed')
        self.assert_idle_source(source_index)
        stream.close()
        # Cancellation withdraws the token, retaining a silent native endpoint.
        op = self.execute(); command = self.command()
        self.call(self.bus, op, 'org.unityconnect.Operation1', 'Cancel')
        harness.wait_for(lambda: self.operation(op)['status'] != 'running')
        self.assert_idle_source(source_index)
        with self.stream(command['data']['token']) as expired: self.assertTrue(self.closed(expired))
        op = self.execute(); self.command()
        self.call(self.bus, self.path, 'org.unityconnect.Device1', 'SetFeatureEnabled', '(sb)', ('microphone', False))
        harness.wait_for(lambda: self.operation(op)['status'] != 'running')
        self.assert_idle_source(source_index)
        with self.assertRaises(GLib.Error): self.execute()
        self.call(self.bus, self.path, 'org.unityconnect.Device1', 'SetFeatureEnabled', '(sb)', ('microphone', True))
        # A crash stops sensor audio without invalidating apps' selected source.
        op = self.execute(); self.command(); self.assertIsNotNone(self.source())
        self.daemon.kill(); self.daemon.wait(timeout=5); self.log.close(); self.peer.close()
        self.start_daemon()
        self.assert_idle_source(source_index)
        # Recovery reuses owned endpoints without duplicate or unrelated modules.
        owned = [m for m in json.loads(self.pulse('--format=json', 'list', 'modules').stdout)
                 if 'unity_phone_microphone' in m.get('argument', '')]
        self.assertEqual(len(owned), 2)
        self.assertEqual(self.pulse('get-default-sink').stdout.strip(), 'baseline_output')
        self.assertEqual(self.pulse('get-default-source').stdout.strip(), 'baseline_input')
        # Endpoints are recreated if the user's audio server restarts.
        for process in reversed(self.sound_processes):
            process.terminate(); process.wait(timeout=5)
        self.sound_processes.clear()
        for tool, log in zip(('pipewire', 'pipewire-pulse', 'wireplumber'), self.sound_logs):
            self.sound_processes.append(subprocess.Popen([tool], env=self.sound_env, stdout=log, stderr=log))
        harness.wait_for(lambda: self.pulse('info', check=False).returncode == 0)
        harness.wait_for(lambda: self.source() is not None, timeout=15)
        self.assert_idle_source(self.source()['index'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
