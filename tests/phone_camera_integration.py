#!/usr/bin/env python3
"""Opt-in native virtual-camera test; never reads a physical camera or phone."""
import json
import os
from pathlib import Path
import struct
import subprocess
import time
import unittest

import integration as harness
import phone_input_integration as audio


@unittest.skipUnless(os.environ.get('UNITY_TEST_NATIVE_CAMERA') == '1',
                     'Set UNITY_TEST_NATIVE_CAMERA=1 to exercise the installed Unity loopback camera')
class NativeCameraIntegration(audio.PhoneInputIntegration):
    test_native_source_packets_authorization_cancel_and_crash_cleanup = None

    @classmethod
    def start_daemon(cls):
        os.environ.pop('UNITY_PHONE_CAMERA_DISABLED', None)
        super().start_daemon()

    def tearDown(self):
        if self._outcome.result.errors or self._outcome.result.failures:
            print('WirePlumber:', (self.dir / 'wireplumber.log').read_text())
            print('Daemon:', (self.dir / 'daemon.log').read_text())
            print(subprocess.run(['wpctl', 'status'], env=self.sound_env, text=True,
                                 capture_output=True, timeout=5).stdout)

    def test_idle_live_and_stopped_camera_remain_native_capture_devices(self):
        camera = next((Path('/dev') / p.name for p in Path('/sys/devices/virtual/video4linux').glob('video*')
                       if (p / 'name').read_text().strip() == 'Unity Phone Camera'), None)
        self.assertIsNotNone(camera, 'Run the camera setup helper first')

        def frame():
            result = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                                     '-f', 'v4l2', '-i', str(camera), '-frames:v', '1',
                                     '-pix_fmt', 'yuv420p', '-threads', '1', '-f', 'rawvideo', 'pipe:1'],
                                    capture_output=True, timeout=8, check=True)
            self.assertEqual(len(result.stdout), 1280 * 720 * 3 // 2)
            return result.stdout[1280 * 100 + 100]

        harness.wait_for(lambda: 'Video Capture' in subprocess.run(
            ['v4l2-ctl', '-d', str(camera), '--all'], capture_output=True, text=True).stdout)
        self.assertLess(frame(), 32, 'Camera must be usable and blank before sharing')
        def pipewire_camera():
            nodes = json.loads(subprocess.run(['pw-dump'], env=self.sound_env,
                capture_output=True, text=True, timeout=5, check=True).stdout)
            return next((n for n in nodes if n.get('info', {}).get('props', {}).get('media.class') == 'Video/Source'
                         and n['info']['props'].get('api.v4l2.path') == str(camera)), None)
        harness.wait_for(pipewire_camera)
        camera_serial = pipewire_camera()['info']['props']['object.serial']
        def portal_frames():
            node = pipewire_camera()
            fps = node['info']['params']['EnumFormat'][0]['framerate']
            subprocess.run(['gst-launch-1.0', '-q', 'pipewiresrc',
                            'target-object=' + str(node['info']['props']['object.serial']), 'num-buffers=2', '!',
                            f'video/x-raw,format=I420,width=1280,height=720,framerate={fps["num"]}/{fps["denom"]}',
                            '!', 'fakesink', 'sync=false'], env=self.sound_env,
                           capture_output=True, timeout=5, check=True)
        time.sleep(2.5)
        portal_frames()
        fingerprint = json.loads(self.cli('discover').stdout)['fingerprint']
        peer = harness.Peer(self.port, fingerprint)
        self.cli('pair', harness.DEVICE); secret = peer.read()['secret']; peer.close()
        self.peer = harness.Peer(self.port, fingerprint, secret)
        self.addCleanup(self.peer.close)
        self.path = '/org/unityconnect/devices/d_' + harness.DEVICE
        name = self.call(self.bus, harness.MANAGER, 'org.unityconnect.Manager1', 'RequestAccess',
                         '(sas)', ('Native camera test', ['read', 'control']))
        self.cli('authorize', name)
        op = self.execute(feature='camera'); command = self.command('camera')
        self.assertLess(frame(), 32, 'Pending consent must retain the idle camera')
        white = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                                '-i', 'color=c=white:s=1280x720', '-frames:v', '1', '-threads', '1',
                                '-f', 'image2pipe', '-vcodec', 'mjpeg', 'pipe:1'],
                               capture_output=True, timeout=5, check=True).stdout
        with self.stream(command['data']['token'], feature='camera') as stream:
            self.ready(stream)
            for _ in range(10):
                stream.sendall(struct.pack('>I', len(white)) + white)
                time.sleep(.07)
            harness.wait_for(lambda: self.operation(op)['status'] == 'completed')
            self.assertGreater(frame(), 200, 'Authenticated JPEGs must reach a native webcam reader')
            self.execute(feature='camera', action='stop')
            harness.wait_for(lambda: self.input_state('camera').get('state') == 'stopped')
        self.assertLess(frame(), 32, 'Stopping must blank the existing native camera')
        # A second independent reader must still work after stop.
        self.assertLess(frame(), 32)
        time.sleep(2.5)
        portal_frames()
        self.assertEqual(pipewire_camera()['info']['props']['object.serial'], camera_serial,
                         'Portal camera apps must retain the same PipeWire capture source')


if __name__ == '__main__':
    unittest.main(verbosity=2)
