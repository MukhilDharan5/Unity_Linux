#!/usr/bin/env python3
"""Fetch the pinned, unmodified upstream scrcpy release; verify before installing."""
import argparse
import hashlib
from pathlib import Path
import platform
import shutil
import tarfile
import tempfile
import urllib.request

VERSION = '5.0.1'
LINUX_SHA256 = '9f969d30cc574816077edecda65719c1c70b0aee1df1ba5fa00779ac07b8fd6e'
SERVER_SHA256 = '764eb6f79811d5211fe9df341120882ba9994c7a61b897d7bf3fb662e53bc536'
ROOT = Path(__file__).resolve().parents[1]


def fetch(name, digest, destination):
    if destination.is_file() and hashlib.sha256(destination.read_bytes()).hexdigest() == digest:
        return
    request = urllib.request.Request(f'https://github.com/Genymobile/scrcpy/releases/download/v{VERSION}/{name}',
                                     headers={'User-Agent': 'Unity-scrcpy-setup'})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read(64 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit(f'Checksum mismatch for {name}')
    destination.write_bytes(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install', type=Path, help='Also copy the client into PREFIX/libexec/unity/scrcpy')
    args = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() not in ('x86_64', 'AMD64'):
        parser.error('The pinned portable client supports Linux x86_64')
    tools = ROOT / '.tools/scrcpy'
    tools.mkdir(parents=True, exist_ok=True)
    archive = tools / f'scrcpy-linux-x86_64-v{VERSION}.tar.gz'
    fetch(archive.name, LINUX_SHA256, archive)
    bundle = tools / f'scrcpy-linux-x86_64-v{VERSION}'
    with tempfile.TemporaryDirectory(dir=tools) as temporary:
        with tarfile.open(archive) as source:
            source.extractall(temporary, filter='data')
        extracted = Path(temporary) / bundle.name
        if hashlib.sha256((extracted / 'scrcpy-server').read_bytes()).hexdigest() != SERVER_SHA256:
            raise SystemExit('Bundled server checksum mismatch')
        bundle.mkdir(exist_ok=True)
        for name in ('scrcpy', 'scrcpy-server', 'scrcpy.png', 'disconnected.png', 'LICENSE'):
            shutil.copyfile(extracted / name, bundle / name)
        (bundle / 'scrcpy').chmod(0o755)
    if args.install:
        target = args.install.expanduser().absolute() / 'libexec/unity/scrcpy'
        target.mkdir(parents=True, exist_ok=True)
        for name in ('scrcpy', 'scrcpy-server', 'scrcpy.png', 'disconnected.png', 'LICENSE'):
            shutil.copyfile(bundle / name, target / name)
        (target / 'scrcpy').chmod(0o755)
    print(f'Verified scrcpy {VERSION}: {bundle}')


if __name__ == '__main__':
    main()
