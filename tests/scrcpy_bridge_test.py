#!/usr/bin/env python3
"""Exercise the real, unmodified scrcpy client against an isolated server fixture."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / 'unity-screen/scrcpy-bridge.py'
sys.path.insert(0, str(BRIDGE.parent))
spec = importlib.util.spec_from_file_location('bridge', BRIDGE)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class BridgeTest(unittest.TestCase):
    def test_pinned_server_and_restricted_bootstrap(self):
        server = ROOT / '.tools/scrcpy/scrcpy-linux-x86_64-v5.0.1/scrcpy-server'
        self.assertEqual(hashlib.sha256(server.read_bytes()).hexdigest(), bridge.SERVER_SHA256)
        env = dict(os.environ, UNITY_SCRCPY_CONTROL='true')
        old = os.environ.copy()
        try:
            os.environ.update(env)
            prefix = ['shell', 'CLASSPATH=/data/local/tmp/scrcpy-server.jar', 'app_process', '/',
                      'com.genymobile.scrcpy.Server', bridge.VERSION]
            self.assertEqual(bridge.server_request(prefix + ['scid=1234abcd', 'audio=false', 'tunnel_forward=true'])['scid'], '1234abcd')
            for args in [['shell', 'id'], prefix + ['scid=ffffffff', 'audio=false', 'tunnel_forward=true'],
                         prefix + ['scid=1234abcd', 'audio=true', 'tunnel_forward=true'],
                         prefix + ['scid=1234abcd', 'audio=false', 'tunnel_forward=true', 'control=false']]:
                with self.assertRaises(ValueError):
                    bridge.server_request(args)
        finally:
            os.environ.clear(); os.environ.update(old)

    def test_virtual_windows_use_native_resize_and_desktop_options(self):
        for desktop in (False, True):
            args = SimpleNamespace(port=12345, control=True, app=None if desktop else 'com.android.settings', desktop=desktop, desktop_mode='android', resizable=True, screen_off=False)
            command = bridge.client_command('scrcpy', 'unity-test', args)
            self.assertIn('--flex-display', command)
            self.assertIn('--display-ime-policy=hide', command)
            self.assertIn('--max-size=2560', command)
            self.assertIn('--new-display=' + ('1920x1080/160' if desktop else '960x1280/160'), command)
            self.assertEqual(any(arg.startswith('--start-app=') for arg in command), not desktop)
            self.assertEqual('--no-vd-system-decorations' in command, not desktop)
        args.desktop_mode = 'samsung_dex'
        command = bridge.client_command('scrcpy', 'unity-test', args)
        self.assertIn('--window-title=Unity · Samsung DeX', command)
        self.assertNotIn('--no-vd-system-decorations', command)

    def test_phone_icons_get_stable_distinct_native_window_identities(self):
        import struct, zlib
        from gi.repository import Gio
        def chunk(kind, payload):
            return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload))
        png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 64, 64, 8, 6, 0, 0, 0))
        png += chunk(b'IDAT', zlib.compress((b'\0' + b'\xff\x80\x20\xff' * 64) * 64)) + chunk(b'IEND', b'')
        previous = os.environ.copy()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            os.environ.update(XDG_CACHE_HOME=str(root / 'cache'), XDG_DATA_HOME=str(root / 'data'))
            try:
                cache = root / 'cache/unity/phone-apps' / ('a' * 32); cache.mkdir(parents=True)
                package = 'org.example.reader'
                (cache / (package + '.json')).write_text(json.dumps({'name':'Reader <test>'}))
                (cache / (package + '.png')).write_bytes(png)
                work = root / 'work'; work.mkdir()
                name, env = bridge.app_presentation('a' * 32, package, root, work)
                self.assertEqual(name, 'Reader <test>')
                self.assertEqual((Path(env['SCRCPY_ICON_DIR']) / 'scrcpy.png').read_bytes(), png)
                desktop = root / 'data/applications' / (env['SDL_APP_ID'] + '.desktop')
                entry = Gio.DesktopAppInfo.new_from_filename(str(desktop))
                self.assertIsNotNone(entry)
                self.assertEqual(entry.get_name(), name)
                self.assertIn('phone-app', entry.get_commandline())
                self.assertTrue(entry.get_nodisplay())
                other = root / 'other'; other.mkdir()
                self.assertNotEqual(env['SDL_APP_ID'], bridge.app_presentation('a' * 32, 'org.example.second', root, other)[1]['SDL_APP_ID'])
            finally:
                os.environ.clear(); os.environ.update(previous)

    def real_client(self, control, app=None, screen_off=False, desktop=False, resizable=False):
        with tempfile.TemporaryDirectory(prefix='unity-scrcpy-client-test-') as directory:
            video = Path(directory) / 'test.h264'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=128x128:r=5',
                            '-frames:v', '1', '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency',
                            '-f', 'h264', str(video)], check=True)
            listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen(2); listener.settimeout(15)
            log = Path(directory) / 'scrcpy.log'
            env = dict(os.environ, SDL_VIDEODRIVER='dummy', SDL_RENDER_DRIVER='software', XDG_CACHE_HOME=directory, XDG_DATA_HOME=directory)
            command = [sys.executable, str(BRIDGE), '--device', 'a' * 32, '--port', str(listener.getsockname()[1])]
            if control: command.append('--control')
            if app: command += ['--app', app]
            if screen_off: command.append('--screen-off')
            if desktop: command.append('--desktop')
            if resizable: command.append('--resizable')
            sockets = []
            with log.open('w') as errors:
                process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, env=env)
                try:
                    line = process.stdout.readline()
                    self.assertTrue(line, log.read_text())
                    ready = json.loads(line)
                    self.assertEqual(ready['version'], bridge.VERSION)
                    stream, _ = listener.accept(); sockets.append(stream)
                    stream.sendall(b'\0')  # upstream forward-tunnel probe
                    if control:
                        controller, _ = listener.accept(); sockets.append(controller)
                    stream.sendall(b'Unity test phone'.ljust(64, b'\0'))
                    stream.sendall(struct.pack('>I', 0x68323634))
                    stream.sendall(struct.pack('>III', 0x80000000, 128, 128))
                    if app:
                        # Upstream sends the app launch to the virtual-display controller.
                        controller.settimeout(5)
                        expected = bytes([16, len(app)]) + app.encode()
                        if screen_off: expected += bytes([10, 0])
                        received = b''
                        while len(received) < len(expected):
                            received += controller.recv(len(expected) - len(received))
                        # Both messages are emitted by the real upstream client.
                        self.assertIn(bytes([16, len(app)]) + app.encode(), received)
                        if screen_off: self.assertIn(bytes([10, 0]), received)
                    frame = video.read_bytes()
                    stream.sendall(struct.pack('>QI', 1 << 61, len(frame)) + frame)
                    time.sleep(1)
                    self.assertIsNone(process.poll(), log.read_text())
                    # Simulate unityd dying: stdin closure must kill scrcpy + adb shim.
                    process.stdin.close()
                    process.wait(timeout=6)
                    output = log.read_text()
                    self.assertIn('Renderer: software', output)
                    self.assertIn('128x128', output)
                    self.assertNotIn('ERROR:', output, output)
                finally:
                    if process.poll() is None: process.terminate(); process.wait(timeout=6)
                    for connection in sockets: connection.close()
                    listener.close()
                    process.stdout.close()

    def test_unmodified_client_with_video_and_control(self): self.real_client(True)
    def test_unmodified_view_only_client(self): self.real_client(False)
    def test_virtual_app_and_physical_screen_off_use_upstream_client(self):
        self.real_client(True, 'com.android.settings', True, resizable=True)
    def test_resizable_desktop_uses_upstream_client(self):
        self.real_client(True, desktop=True, resizable=True)


if __name__ == '__main__': unittest.main()
