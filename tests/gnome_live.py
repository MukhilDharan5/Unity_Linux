#!/usr/bin/env python3
"""Opt-in hardware test. Briefly disables the panel; never saves screen pixels."""
import argparse
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

import gi
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf, Gio, GLib

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('guard', ROOT / 'unity-screen/display-guard.py')
guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)


def topology():
    return {o['name']: {k: o[k] for k in ('enabled', 'primary', 'pos', 'scale', 'currentModeId')}
        for o in guard.list_outputs()}


def kernel_panel_state():
    connectors = list(Path('/sys/class/drm').glob('card*-eDP-*'))
    assert connectors, 'No kernel eDP connector is available for physical power validation'
    return {connector.name: {name: (connector / name).read_text().strip() for name in ('enabled', 'dpms')}
        for connector in connectors}


def kernel_panel_off():
    for state in kernel_panel_state().values():
        assert state == {'enabled': 'disabled', 'dpms': 'Off'}, f'Physical panel stayed powered: {state}'


def power_mode():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus.call_sync('org.gnome.Mutter.DisplayConfig', '/org/gnome/Mutter/DisplayConfig',
        'org.freedesktop.DBus.Properties', 'Get',
        GLib.Variant('(ss)', ('org.gnome.Mutter.DisplayConfig', 'PowerSaveMode')),
        None, Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]


@contextmanager
def state_directory():
    directory = Path(tempfile.mkdtemp(prefix='unity-gnome-live-'))
    try: yield str(directory)
    finally:
        if (directory / 'display-backlight.json').exists():
            print('Display recovery journal retained in ' + str(directory), file=sys.stderr)
        else: shutil.rmtree(directory)


def exercise(helper, ending):
    original = topology()
    original_power, original_kernel = power_mode(), kernel_panel_state()
    assert any(o['enabled'] for o in original.values()), 'An active monitor is required'
    with state_directory() as directory:
        process = subprocess.Popen(['/usr/bin/python3', str(helper), '--control', '--phone-display', '--state-dir', directory],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        events = queue.Queue(); frames = queue.Queue(); errors = []
        def read_exact(length):
            data = bytearray()
            while len(data) < length:
                chunk = process.stdout.read(length-len(data))
                if not chunk: raise EOFError()
                data.extend(chunk)
            return bytes(data)
        def pixels():
            try:
                while True:
                    length, = struct.unpack('>I', read_exact(4)); assert 4 <= length <= 262144
                    loader = GdkPixbuf.PixbufLoader.new_with_type('jpeg'); loader.write(read_exact(length)); loader.close()
                    image = loader.get_pixbuf(); width, height = image.get_width(), image.get_height()
                    assert max(width, height) <= 1280 and width * height <= 921600
                    frames.put(time.monotonic())
            except EOFError: pass
            except Exception as error: errors.append(str(error))
        def status():
            for line in process.stderr:
                try: events.put(json.loads(line))
                except ValueError: errors.append(line.decode(errors='replace').strip())
        readers = [threading.Thread(target=target, daemon=True) for target in (pixels, status)]
        for reader in readers: reader.start()
        def send(action, data=None):
            process.stdin.write((json.dumps({'id': action, 'action': action, 'data': data or {}})+'\n').encode())
            process.stdin.flush()
        def wait_for(predicate, seconds=15, heartbeat=True):
            end = time.monotonic()+seconds
            while time.monotonic() < end:
                if predicate(): return
                assert process.poll() is None, f'Capture stopped: {errors}'
                if heartbeat: send('heartbeat')
                time.sleep(.1)
            raise AssertionError(f'Timed out: {errors}')
        def state_matches(predicate):
            while not events.empty():
                event = events.get_nowait()
                if event.get('ok') is False: raise AssertionError(event)
                if predicate(event): return True
            return False
        try:
            wait_for(lambda: not frames.empty())
            wait_for(lambda: state_matches(lambda e: e.get('display_available')))
            send('display', {'on': False})
            wait_for(lambda: state_matches(lambda e: e.get('phone_primary') and e.get('display_on') is False))
            active = guard.list_outputs()
            kernel_panel_off()
            assert not any(o['enabled'] for o in active if o['type'] == 7), 'Built-in panel stayed on'
            assert any(o['enabled'] and o['primary'] for o in active if o['type'] != 7), 'Phone monitor is not primary'
            checkpoint = time.monotonic()
            wait_for(lambda: any(t > checkpoint for t in list(frames.queue)))
            send('input', {'kind': 'motion', 'x': .5, 'y': .5, 'seq': 1})
            wait_for(lambda: state_matches(lambda e: e.get('id') == 'input' and e.get('ok') is True))
            # The input must not silently wake the frozen physical scanout.
            time.sleep(.3); kernel_panel_off()
            print(f'{ending}: unattended JPEG decode, kernel eDP disabled/DPMS Off, virtual primary, further frames and native pointer input passed', flush=True)
            if ending == 'close': process.stdin.close()
            elif ending == 'crash': process.kill()
            elif ending == 'lease':
                wait_for(lambda: any(o['enabled'] for o in guard.list_outputs() if o['type'] == 7), seconds=9, heartbeat=False)
                process.stdin.close()
            process.wait(timeout=10)
        finally:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=3)
            for stream in (process.stdin, process.stdout, process.stderr):
                if not stream.closed: stream.close()
            for reader in readers: reader.join(timeout=1)
            # Also exercise journal recovery if the compositor took longer to restore.
            for _ in range(100):
                try:
                    if topology() == original and power_mode() == original_power and kernel_panel_state() == original_kernel: break
                except GLib.Error: pass  # A compositor monitor reconfiguration can be transient.
                time.sleep(.1)
            if topology() != original:
                subprocess.run(['/usr/bin/python3', str(helper.with_name('display-guard.py')), '--state-dir', directory, '--recover'], timeout=20, check=True)
            assert topology() == original, 'Original monitor topology was not restored'
            assert power_mode() == original_power, 'Original display power mode was not restored'
            assert kernel_panel_state() == original_kernel, 'Kernel panel power was not restored'
        assert not (Path(directory) / 'display-backlight.json').exists(), 'Recovery journal remains'
        print(f'{ending}: original monitor layout restored and virtual monitor removed', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exercise-panel-off', action='store_true', required=True)
    parser.add_argument('--helper', type=Path, default=ROOT / 'unity-screen/screen-capture.py')
    args = parser.parse_args()
    for ending in ('close', 'crash', 'lease'): exercise(args.helper, ending)


if __name__ == '__main__': main()
