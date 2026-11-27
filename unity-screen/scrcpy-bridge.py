#!/usr/bin/env python3
"""Run unmodified scrcpy; replace only its ADB deployment/tunnel bootstrap.

The Android APK already contains the verified server. Unity owns the encrypted
tunnels. No ADB daemon, wireless debugging connection, or arbitrary shell API is
exposed. stdout is a private JSON startup channel to unityd.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

from phone_app_launcher import PhoneAppLauncher, app_name

VERSION = '5.0.1'
SERVER_SHA256 = '764eb6f79811d5211fe9df341120882ba9994c7a61b897d7bf3fb662e53bc536'


def server_request(args):
    prefix = ['shell', 'CLASSPATH=/data/local/tmp/scrcpy-server.jar',
              'app_process', '/', 'com.genymobile.scrcpy.Server', VERSION]
    if args[:len(prefix)] != prefix:
        raise ValueError('Only the pinned scrcpy server may be started')
    options = dict(item.split('=', 1) for item in args[len(prefix):])
    scid = options.get('scid', '')
    if not re.fullmatch('[0-7][0-9a-f]{7}', scid):
        raise ValueError('Invalid scrcpy session ID')
    if options.get('audio') != 'false' or options.get('tunnel_forward') != 'true':
        raise ValueError('Expected video/control forward tunnel')
    if options.get('control', 'true') != os.environ['UNITY_SCRCPY_CONTROL']:
        raise ValueError('Unexpected scrcpy control mode')
    expected_display = ('1920x1080/160' if os.environ.get('UNITY_SCRCPY_DESKTOP') == 'true' else
                        ('960x1280/160' if os.environ.get('UNITY_SCRCPY_RESIZABLE') == 'true' else '1080x1920/420') if os.environ.get('UNITY_SCRCPY_APP') else None)
    if options.get('new_display') != expected_display:
        raise ValueError('Unexpected scrcpy display mode')
    if options.get('flex_display', 'false') != os.environ.get('UNITY_SCRCPY_RESIZABLE', 'false'):
        raise ValueError('Unexpected scrcpy resize mode')
    return {'type': 'start', 'version': VERSION, 'scid': scid}


def adb(args):
    serial = os.environ['UNITY_SCRCPY_SERIAL']
    if args == ['start-server']:
        return
    if args == ['devices', '-l']:
        print(f'List of devices attached\n{serial}\tdevice product:unity model:Unity device:unity transport_id:1\n')
        return
    if args[:2] != ['-s', serial]:
        raise ValueError('Unexpected scrcpy device')
    args = args[2:]
    if len(args) == 3 and args[0] == 'push' and args[2] == '/data/local/tmp/scrcpy-server.jar':
        if hashlib.sha256(Path(args[1]).read_bytes()).hexdigest() != SERVER_SHA256:
            raise ValueError('scrcpy server differs from the Android bundled server; run setup-scrcpy.py')
        return
    if len(args) == 3 and args[0] == 'forward':
        if args[1] == '--remove' and re.fullmatch(r'tcp:\d{1,5}', args[2]):
            return
        if re.fullmatch(r'tcp:\d{1,5}', args[1]) and re.fullmatch('localabstract:scrcpy_[0-7][0-9a-f]{7}', args[2]):
            return
    request = server_request(args)
    with socket.socket(socket.AF_UNIX) as connection:
        connection.connect(os.environ['UNITY_SCRCPY_BOOTSTRAP'])
        connection.sendall(json.dumps(request).encode() + b'\n')
        # scrcpy monitors the lifetime of its adb shell process as the server.
        while connection.recv(1024):
            pass


def client_command(executable, serial, args):
    virtual = bool(args.app or args.desktop)
    command = [str(executable), '--serial=' + serial, '--no-audio',
               '--force-adb-forward', '--tunnel-port=' + str(args.port), '--max-size=' + ('2560' if virtual else '1280'),
               '--max-fps=30', '--video-bit-rate=4M', '--no-clipboard-autosync']
    if virtual:
        command += ['--new-display=' + ('1920x1080/160' if args.desktop else '960x1280/160' if args.resizable else '1080x1920/420'),
                    '--no-power-on', '--keep-active', '--display-ime-policy=hide',
                    '--window-title=Unity · ' + ('Samsung DeX' if args.desktop and args.desktop_mode == 'samsung_dex' else 'Phone desktop' if args.desktop else args.app)]
        if not args.desktop: command.append('--no-vd-system-decorations')
        if args.resizable: command.append('--flex-display')
        if args.app: command.append('--start-app=' + args.app)
    else:
        command += ['--no-cleanup', '--window-title=Unity · Phone screen']
    if args.screen_off:
        command.append('--turn-screen-off')
    if not args.control:
        command.append('--no-control')
    return command


def app_presentation(device, package, bundle, directory):
    """Use phone-provided assets and a stable compositor identity for this app."""
    launcher = PhoneAppLauncher(device, package)
    name = None
    try:
        metadata = json.loads((launcher.cache / (package + '.json')).read_text())
        candidate = metadata.get('name') if isinstance(metadata, dict) else None
        if isinstance(candidate, str):
            name = app_name(candidate, package)
    except (OSError, ValueError):
        pass
    raw = launcher.cached_icon()
    env = {'SDL_APP_ID': launcher.identity, 'SDL_VIDEO_X11_WMCLASS': launcher.identity}
    if raw is not None:
        icons = Path(directory) / 'icons'; icons.mkdir()
        (icons / 'scrcpy.png').write_bytes(raw)
        disconnected = bundle / 'disconnected.png'
        if disconnected.is_file(): shutil.copyfile(disconnected, icons / 'disconnected.png')
        env['SCRCPY_ICON_DIR'] = str(icons)
    if raw is not None or launcher.desktop.is_file():
        ctl = Path(__file__).resolve().with_name('unityctl')
        if not ctl.is_file(): ctl = shutil.which('unityctl') or 'unityctl'
        launcher.register(name, ctl, icon=raw)
    return name or package, env


def run(args):
    base = Path(__file__).resolve().parent
    bundle = base / 'scrcpy'
    if not (bundle / 'scrcpy').is_file():
        bundle = base.parent / '.tools/scrcpy/scrcpy-linux-x86_64-v5.0.1'
    executable, server = bundle / 'scrcpy', bundle / 'scrcpy-server'
    if not executable.is_file() or not server.is_file():
        raise RuntimeError('Install the pinned scrcpy components with Unity_Linux/scripts/setup-scrcpy.py')
    if hashlib.sha256(server.read_bytes()).hexdigest() != SERVER_SHA256:
        raise RuntimeError('scrcpy server checksum mismatch')
    with tempfile.TemporaryDirectory(prefix='unity-scrcpy-') as directory:
        endpoint = str(Path(directory) / 'bootstrap')
        broker = socket.socket(socket.AF_UNIX)
        broker.bind(endpoint)
        broker.listen(1)
        broker.settimeout(1)
        env = dict(os.environ, ADB=str(Path(__file__).resolve()), SCRCPY_SERVER_PATH=str(server),
                   UNITY_SCRCPY_ADB='1', UNITY_SCRCPY_BOOTSTRAP=endpoint,
                   UNITY_SCRCPY_SERIAL='unity-' + args.device, UNITY_SCRCPY_CONTROL=str(args.control).lower(),
                   UNITY_SCRCPY_APP=args.app or '', UNITY_SCRCPY_DESKTOP=str(args.desktop).lower(),
                   UNITY_SCRCPY_DESKTOP_MODE=args.desktop_mode,
                   UNITY_SCRCPY_RESIZABLE=str(args.resizable).lower())
        command = client_command(executable, env['UNITY_SCRCPY_SERIAL'], args)
        if args.app:
            try:
                name, presentation = app_presentation(args.device, args.app, bundle, directory)
                env.update(presentation)
                command = [('--window-title=' + name) if value.startswith('--window-title=') else value for value in command]
            except OSError as error:
                print('Could not cache phone app presentation: ' + str(error), file=sys.stderr)
        process = subprocess.Popen(command, env=env, stdout=sys.stderr, stderr=sys.stderr, start_new_session=True)
        stopped = threading.Event()

        def stop(*_):
            stopped.set()
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

        def lifeline():
            # Closing unityd's stdin pipe also stops the entire process group.
            while os.read(sys.stdin.fileno(), 1):
                pass
            stop()

        def bootstrap():
            while not stopped.is_set():
                try:
                    connection, _ = broker.accept()
                except socket.timeout:
                    continue
                except OSError:
                    return
                with connection:
                    connection.settimeout(10)
                    line = connection.makefile('rb').readline(2049)
                    request = json.loads(line)
                    if len(line) > 2048 or request.get('version') != VERSION or not re.fullmatch('[0-7][0-9a-f]{7}', request.get('scid', '')):
                        stop()
                        return
                    print(json.dumps(request), flush=True)
                    stopped.wait()
                return

        threading.Thread(target=lifeline, daemon=True).start()
        threading.Thread(target=bootstrap, daemon=True).start()
        try:
            return process.wait()
        finally:
            stop()
            broker.close()


def main():
    if os.environ.get('UNITY_SCRCPY_ADB') == '1':
        adb(sys.argv[1:])
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', required=True)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--control', action='store_true')
    parser.add_argument('--app')
    parser.add_argument('--screen-off', action='store_true')
    parser.add_argument('--desktop', action='store_true')
    parser.add_argument('--resizable', action='store_true')
    parser.add_argument('--desktop-mode', choices=['android', 'samsung_dex'], default='android')
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{32}', args.device) or not 1 <= args.port <= 65535:
        parser.error('Invalid device or loopback port')
    if args.app is not None and (len(args.app) > 255 or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*', args.app)):
        parser.error('Invalid app package')
    if args.desktop and args.app or args.resizable and not (args.app or args.desktop):
        parser.error('Choose one virtual app or desktop for dynamic resizing')
    if args.desktop_mode != 'android' and not args.desktop:
        parser.error('Samsung DeX requires desktop mode')
    if (args.app or args.desktop or args.screen_off) and not args.control:
        parser.error('Apps and screen-off require control')
    return run(args)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
