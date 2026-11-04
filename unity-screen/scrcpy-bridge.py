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
import socket
import subprocess
import sys
import tempfile
import threading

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
                   UNITY_SCRCPY_SERIAL='unity-' + args.device, UNITY_SCRCPY_CONTROL=str(args.control).lower())
        command = [str(executable), '--serial=' + env['UNITY_SCRCPY_SERIAL'], '--no-audio',
                   '--force-adb-forward', '--tunnel-port=' + str(args.port), '--max-size=1280',
                   '--max-fps=30', '--video-bit-rate=4M', '--no-cleanup', '--no-clipboard-autosync',
                   '--window-title=Unity · Phone screen']
        if not args.control:
            command.append('--no-control')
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
            while sys.stdin.buffer.read(1):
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
    args = parser.parse_args()
    if not re.fullmatch('[0-9a-f]{32}', args.device) or not 1 <= args.port <= 65535:
        parser.error('Invalid device or loopback port')
    return run(args)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
