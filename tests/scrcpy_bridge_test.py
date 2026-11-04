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

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / 'unity-screen/scrcpy-bridge.py'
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

    def real_client(self, control):
        with tempfile.TemporaryDirectory(prefix='unity-scrcpy-client-test-') as directory:
            video = Path(directory) / 'test.h264'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=128x128:r=5',
                            '-frames:v', '1', '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency',
                            '-f', 'h264', str(video)], check=True)
            listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen(2); listener.settimeout(15)
            log = Path(directory) / 'scrcpy.log'
            env = dict(os.environ, SDL_VIDEODRIVER='dummy', SDL_RENDER_DRIVER='software')
            command = [sys.executable, str(BRIDGE), '--device', 'a' * 32, '--port', str(listener.getsockname()[1])]
            if control: command.append('--control')
            sockets = []
            with log.open('w') as errors:
                process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, env=env)
                try:
                    ready = json.loads(process.stdout.readline())
                    self.assertEqual(ready['version'], bridge.VERSION)
                    stream, _ = listener.accept(); sockets.append(stream)
                    stream.sendall(b'\0')  # upstream forward-tunnel probe
                    if control:
                        controller, _ = listener.accept(); sockets.append(controller)
                    stream.sendall(b'Unity test phone'.ljust(64, b'\0'))
                    stream.sendall(struct.pack('>I', 0x68323634))
                    stream.sendall(struct.pack('>III', 0x80000000, 128, 128))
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


if __name__ == '__main__': unittest.main()
