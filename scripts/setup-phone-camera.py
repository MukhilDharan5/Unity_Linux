#!/usr/bin/env python3
"""Set up the native Unity webcam without unloading other virtual cameras."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

LABEL = 'Unity Phone Camera'
ROOT = Path('/sys/devices/virtual/video4linux')


def find_camera():
    for entry in sorted(ROOT.glob('video*')):
        if (entry / 'name').read_text().strip() == LABEL:
            return Path('/dev') / entry.name
    return None


def run(*args):
    subprocess.run(args, check=True, timeout=30)


def ensure_camera():
    tools = {name: shutil.which(name) for name in ('modprobe', 'v4l2loopback-ctl', 'v4l2-ctl')}
    if not all(tools.values()):
        raise SystemExit('Install the v4l2loopback kernel module, v4l2loopback utilities, and v4l-utils first. See docs/phone-inputs.md.')
    camera = find_camera()
    if camera is None:
        # A loaded module ignores parameters. Dynamic add works alongside OBS
        # and other existing loopback devices, with an automatically free number.
        run(tools['modprobe'], 'v4l2loopback', 'devices=0')
        run(tools['v4l2loopback-ctl'], 'add', '-n', LABEL, '-x', '1')
        camera = find_camera()
    if camera is None:
        raise SystemExit('The v4l2loopback driver did not create Unity Phone Camera')
    run(tools['v4l2-ctl'], '-d', str(camera), '--set-ctrl=timeout=2000,sustain_framerate=1')
    print(f'{LABEL}: {camera}')
    return camera


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Create the webcam and restore it automatically after reboot (requires root)')
    parser.add_argument('--ensure', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not (args.apply or args.ensure):
        camera = find_camera()
        print(f'{LABEL}: {camera}' if camera else 'Unity Phone Camera is not set up.')
        print(f'One-time setup: sudo {sys.executable} {Path(__file__).resolve()} --apply')
        return
    if os.geteuid() != 0:
        raise SystemExit('Run with sudo for kernel-device setup. Normal camera sharing runs as your user.')
    ensure_camera()
    if args.apply:
        helper = Path('/usr/local/libexec/unity-phone-camera-setup.py')
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_bytes(Path(__file__).read_bytes()); helper.chmod(0o755)
        python = shutil.which('python3')
        unit = Path('/etc/systemd/system/unity-phone-camera.service')
        unit.write_text('[Unit]\nDescription=Unity Phone virtual webcam\nAfter=systemd-udev-settle.service\n\n'
            '[Service]\nType=oneshot\nRemainAfterExit=yes\n'
            f'ExecStart={python} {helper} --ensure\n\n[Install]\nWantedBy=multi-user.target\n')
        run('systemctl', 'daemon-reload')
        run('systemctl', 'enable', 'unity-phone-camera.service')
        print('Camera setup saved. Start Phone camera in Unity, then select it in your camera app.')


if __name__ == '__main__':
    main()
