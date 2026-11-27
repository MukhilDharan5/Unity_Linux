#!/usr/bin/env python3
"""Real unityd/CLI/D-Bus/pinned TLS, with only the phone and GUI endpoint simulated."""
import hashlib
import json
import socket
import ssl
import struct
import subprocess
import unittest
from gi.repository import GLib
import integration as h


class ScrcpyIntegration(h.Integration):
    @classmethod
    def setUpClass(cls):
        h.CAPS.extend({'id': f, 'status': 'available', 'reason': ''} for f in ('scrcpy', 'unlock', 'apps'))
        super().setUpClass()
        (cls.bin / 'scrcpy-bridge.py').write_text('''import argparse,json,socket,sys,threading
p=argparse.ArgumentParser();p.add_argument('--device');p.add_argument('--port',type=int);p.add_argument('--control',action='store_true');p.add_argument('--app');p.add_argument('--screen-off',action='store_true');p.add_argument('--desktop',action='store_true');p.add_argument('--resizable',action='store_true');p.add_argument('--desktop-mode');a=p.parse_args()
print(json.dumps({'type':'start','version':'5.0.1','scid':'1234abcd'}),flush=True)
sockets=[]
def close():
 sys.stdin.buffer.read();[s.close() for s in sockets]
threading.Thread(target=close,daemon=True).start()
for name in (['video','control'] if a.control else ['video']):
 s=socket.create_connection(('127.0.0.1',a.port));sockets.append(s);s.sendall(('local-'+name).encode())
def read(s):
 try:
  while s.recv(1024):pass
 except OSError:pass
threads=[threading.Thread(target=read,args=(s,)) for s in sockets]
for t in threads:t.start()
for t in threads:t.join()
''')

    def command(self, feature, action):
        while True:
            message = self.peer.read()
            if message['type'] == 'ping': self.peer.send({'type': 'pong'})
            if message.get('feature') == feature and message.get('action') == action: return message

    def execute(self, feature, action, data=None):
        return self.call(self.bus, self.path, 'org.unityconnect.Device1', 'Execute', '(sss)', (feature, action, json.dumps(data or {})))

    def operation(self, op): return json.loads(self.call(self.bus, op, 'org.unityconnect.Operation1', 'GetState'))

    def tunnel(self, command, channel, token=None):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
        stream = context.wrap_socket(socket.create_connection(('127.0.0.1', self.port)), server_hostname='unity.local')
        stream.settimeout(5)
        self.assertEqual(hashlib.sha256(stream.getpeercert(binary_form=True)).hexdigest(), self.fingerprint)
        message = json.dumps({'type': 'scrcpy_hello', 'version': 1, 'device_id': h.DEVICE,
                              'token': token or command['data']['token'], 'channel': channel}).encode()
        stream.sendall(struct.pack('>I', len(message)) + message)
        return stream

    def scrcpy_state(self): return json.loads(self.cli('status', h.DEVICE).stdout)['state'].get('scrcpy', {})

    def assert_closed(self, stream):
        try: self.assertEqual(stream.recv(100), b'')
        except (ConnectionError, ssl.SSLError): pass

    def start(self, control=True, **options):
        op = self.execute('scrcpy', 'start', dict(options, control=control))
        command = self.command('scrcpy', 'start')
        self.assertEqual(command['data']['control'], control)
        for field, value in options.items(): self.assertEqual(command['data'].get(field), value)
        streams = []
        for channel, name in enumerate(['video', 'control'] if control else ['video']):
            stream = self.tunnel(command, channel); streams.append(stream)
            self.assertEqual(stream.recv(100), ('local-' + name).encode())
            stream.sendall(('phone-' + name).encode())
        h.wait_for(lambda: self.operation(op)['status'] == 'completed')
        self.assertEqual(self.scrcpy_state()['state'], 'streaming')
        return command, streams

    def test_end_to_end(self):
        info = json.loads(self.cli('discover').stdout); self.fingerprint = info['fingerprint']
        peer = h.Peer(self.port, self.fingerprint, automatic_clipboard=False)
        self.cli('pair', h.DEVICE); secret = peer.read()['secret']; peer.close()
        self.peer = h.Peer(self.port, self.fingerprint, secret, automatic_clipboard=False)
        self.path = '/org/unityconnect/devices/d_' + h.DEVICE
        h.wait_for(lambda: 'connected' in self.cli('list').stdout)
        with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start')
        name = self.call(self.bus, h.MANAGER, 'org.unityconnect.Manager1', 'RequestAccess', '(sas)', ('scrcpy test', ['read', 'control']))
        self.cli('authorize', name)
        for data in [{'control': 'true'}, {'shell': 'id'}]:
            with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start', data)
        op = self.execute('scrcpy', 'start', {'control': True}); command = self.command('scrcpy', 'start')
        with self.tunnel(command, 0, '00' * 32) as stream: self.assert_closed(stream)
        with self.tunnel(command, 2) as stream: self.assert_closed(stream)
        video = self.tunnel(command, 0); self.assertEqual(video.recv(100), b'local-video'); video.sendall(b'phone-video')
        with self.tunnel(command, 0) as replay: self.assert_closed(replay)
        control = self.tunnel(command, 1); self.assertEqual(control.recv(100), b'local-control'); control.sendall(b'phone-control')
        h.wait_for(lambda: self.operation(op)['status'] == 'completed')
        with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start')
        stop = self.execute('scrcpy', 'stop'); h.wait_for(lambda: self.operation(stop)['status'] == 'completed')
        self.assert_closed(video); self.assert_closed(control); video.close(); control.close()
        with self.tunnel(command, 0) as stale: self.assert_closed(stale)
        # A capture failure after startup must replace the incidental TLS EOF.
        command, streams = self.start()
        self.peer.send({'type':'result','id':command['id'],'ok':False,'data':{},'error':'Phone capture service stopped'})
        h.wait_for(lambda:self.scrcpy_state().get('state')=='failed')
        self.assertEqual(self.scrcpy_state()['error'],'Phone capture service stopped')
        for stream in streams:self.assert_closed(stream);stream.close()
        command, streams = self.start(False)
        with self.tunnel(command, 1) as extra: self.assert_closed(extra)
        self.cli('feature', h.DEVICE, 'scrcpy', '--disable')
        self.assert_closed(streams[0]); streams[0].close()
        h.wait_for(lambda: self.scrcpy_state().get('state') not in ('starting', 'streaming'))
        with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start')
        self.cli('feature', h.DEVICE, 'scrcpy')
        # Apps are explicit request/reply data, with the same public access gate.
        listing = self.execute('apps', 'list'); request = self.command('apps', 'list')
        self.peer.send({'type':'result','id':request['id'],'ok':True,'data':{'apps':[{'name':'Settings','package':'com.android.settings'}]},'error':''})
        h.wait_for(lambda:self.operation(listing)['status']=='completed')
        self.assertEqual(self.operation(listing)['result']['apps'][0]['package'], 'com.android.settings')
        command, streams = self.start(app='com.android.settings', screen_off=True, resizable=True)
        self.assertEqual(self.scrcpy_state()['app'], 'com.android.settings')
        self.assertTrue(self.scrcpy_state()['screen_off'])
        # Independent app windows have isolated channel tokens and shutdown.
        first_command, first_streams = command, streams
        second_command, second_streams = self.start(app='org.example.reader', resizable=True)
        self.assertEqual(self.scrcpy_state()['session_count'], 2)
        with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start', {'app':'org.example.reader'})
        with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start', {'desktop':True})
        stop = self.execute('scrcpy', 'stop', {'session_id':first_command['id']})
        h.wait_for(lambda:self.operation(stop)['status']=='completed')
        for stream in first_streams: self.assert_closed(stream); stream.close()
        h.wait_for(lambda:self.scrcpy_state()['session_count']==1)
        self.assertEqual(self.scrcpy_state()['app'], 'org.example.reader')
        command, streams = second_command, second_streams
        # A fifth app is accepted; there is no application-count cap.
        for number in range(3, 7):
            _, extra_streams = self.start(app=f'org.example.extra{number}', resizable=True)
            streams += extra_streams
        self.assertEqual(self.scrcpy_state()['session_count'], 5)
        # Revoking app access ends only virtual-app sharing and invalidates starts.
        self.cli('feature', h.DEVICE, 'apps', '--disable')
        for stream in streams: self.assert_closed(stream); stream.close()
        h.wait_for(lambda: self.scrcpy_state().get('state') not in ('starting','streaming'))
        with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start', {'app':'com.android.settings'})
        self.cli('feature', h.DEVICE, 'apps')
        command, streams = self.start(desktop=True, desktop_mode='samsung_dex', resizable=True)
        self.assertTrue(self.scrcpy_state()['desktop'])
        self.assertTrue(self.scrcpy_state()['resizable'])
        self.cli('feature', h.DEVICE, 'apps', '--disable')
        for stream in streams: self.assert_closed(stream); stream.close()
        h.wait_for(lambda: self.scrcpy_state().get('state') not in ('starting','streaming'))
        with self.assertRaises(GLib.Error): self.execute('scrcpy', 'start', {'desktop':True})
        self.cli('feature', h.DEVICE, 'apps')
        command, streams = self.start()
        self.peer.send({'type': 'capabilities', 'capabilities': [c for c in h.CAPS if c['id'] != 'scrcpy']})
        for stream in streams: self.assert_closed(stream); stream.close()
        h.wait_for(lambda: self.scrcpy_state().get('state') not in ('starting', 'streaming'))
        # Unlock transports no secret and reports credential_required honestly.
        unlock = subprocess.Popen([self.bin / 'unityctl', 'unlock', h.DEVICE, '--without-credential'], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        request = self.command('unlock', 'unlock'); self.assertEqual(request['data'], {})
        self.peer.send({'type': 'result', 'id': request['id'], 'ok': True,
                        'data': {'state': 'credential_required', 'reason': 'Authenticate on phone'}, 'error': ''})
        output, errors = unlock.communicate(timeout=5)
        self.assertEqual(unlock.returncode, 0, errors)
        self.assertEqual(json.loads(output)['result']['state'], 'credential_required')
        # Credential input exists only in the encrypted command, never operation state.
        secret = 'fixture-1234'
        operation = self.execute('unlock', 'unlock', {'credential': secret})
        request = self.command('unlock', 'unlock'); self.assertEqual(request['data'], {'credential': secret})
        self.peer.send({'type': 'result', 'id': request['id'], 'ok': True, 'data': {'state': 'unlocked'}, 'error': ''})
        h.wait_for(lambda: self.operation(operation)['status'] == 'completed')
        self.assertNotIn(secret, json.dumps(self.operation(operation)))
        self.assertNotIn(secret, (self.dir / 'daemon.log').read_text())
        self.peer.send({'type': 'capabilities', 'capabilities': h.CAPS})
        h.wait_for(lambda: any(c['id'] == 'scrcpy' and c['status'] == 'available' for c in json.loads(self.cli('capabilities', h.DEVICE).stdout)))
        # The Android Sharing button requests scrcpy through the paired control link.
        request_id = 'ac' * 16
        self.peer.send({'type':'request','id':request_id,'feature':'scrcpy','action':'start','data':{'control':False}})
        accepted = None; command = None
        while accepted is None or command is None:
            message = self.peer.read()
            if message['type'] == 'ping': self.peer.send({'type':'pong'})
            if message.get('id') == request_id and message['type'] == 'result': accepted = message
            if message.get('feature') == 'scrcpy' and message.get('action') == 'start': command = message
        self.assertTrue(accepted['ok'])
        self.assertFalse(command['data']['control'])
        stream = self.tunnel(command,0); self.assertEqual(stream.recv(100),b'local-video')
        h.wait_for(lambda:self.scrcpy_state().get('state') == 'streaming')
        self.peer.close();self.assert_closed(stream);stream.close()


if __name__ == '__main__': unittest.main()
