#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/env.sh"
cd "$UNITY_ROOT"
if [[ ! -x .tools/scrcpy/scrcpy-linux-x86_64-v5.0.1/scrcpy ]]; then
    printf 'Run python3 scripts/setup-scrcpy.py first\n' >&2
    exit 1
fi
cargo build --locked --release --workspace
mkdir -p dist
cp target/release/unityd target/release/unityctl dist/
cp target/release/libpam_unity.so dist/pam_unity.so
cp scripts/setup-phone-auth.py dist/
cp unity-screen/screen-capture.py dist/
cp unity-media/thumbnail.py dist/media-thumbnail.py
cp unity-screen/display-guard.py dist/
cp unity-screen/scrcpy-bridge.py dist/
cp unity-screen/phone_app_launcher.py dist/
cp unity-screen/phone-unlock.py dist/
mkdir -p dist/scrcpy
cp .tools/scrcpy/scrcpy-linux-x86_64-v5.0.1/{scrcpy,scrcpy-server,scrcpy.png,disconnected.png,LICENSE} dist/scrcpy/
cp scripts/setup-screen-sharing.py scripts/setup-phone-camera.py dist/
cp unity-firefox/firefox-host.py dist/
python3 - <<'PY'
from pathlib import Path
import hashlib
import json

directory = Path('dist')
items = []
for name in ('unityd', 'unityctl', 'pam_unity.so', 'setup-phone-auth.py', 'screen-capture.py', 'display-guard.py', 'setup-screen-sharing.py', 'setup-phone-camera.py', 'firefox-host.py', 'media-thumbnail.py', 'scrcpy-bridge.py', 'phone_app_launcher.py', 'phone-unlock.py', 'scrcpy/scrcpy', 'scrcpy/scrcpy-server', 'scrcpy/scrcpy.png', 'scrcpy/disconnected.png', 'scrcpy/LICENSE'):
    data = (directory / name).read_bytes()
    items.append({'file': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
(directory / 'manifest.json').write_text(json.dumps({'version': '0.1.0', 'linux': 'x86_64', 'artifacts': items}, indent=2) + '\n')
(directory / 'SHA256SUMS').write_text(''.join(f"{item['sha256']}  {item['file']}\n" for item in items))
PY
printf 'Built binaries in %s/dist\n' "$UNITY_ROOT"
