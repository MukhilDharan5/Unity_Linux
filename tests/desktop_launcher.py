#!/usr/bin/env python3
"""Exercise installed app-menu entries without a desktop-specific shell PATH."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ENTRY = 'share/applications/org.unityconnect.Unity.desktop'
sys.path.insert(0, str(ROOT / 'unity-screen'))
from phone_app_launcher import PhoneAppLauncher


class DesktopLauncher(unittest.TestCase):
    def install(self, prefix, *options):
        subprocess.run(['/usr/bin/python3', str(ROOT / 'scripts/install.py'),
                        '--component', 'gtk', '--prefix', str(prefix), *options],
                       check=True, capture_output=True, text=True)

    def test_menu_launch_without_local_bin_on_kde_and_gnome(self):
        with tempfile.TemporaryDirectory(prefix='unity-desktop-launcher-') as directory:
            for name in ('prefix', 'prefix with spaces', 'prefix $ ` literal'):
                prefix = Path(directory) / name
                self.install(prefix)
                # Keep the real installed wrapper, but replace its fixed CLI
                # with a recorder so this test never starts a real phone client.
                recorder = prefix / 'libexec/unity/unityctl'
                recorder.parent.mkdir(parents=True)
                recorder.write_text(
                    '#!/usr/bin/python3\nimport json, os, sys\n'
                    'from pathlib import Path\n'
                    'Path(os.environ["UNITY_DESKTOP_TEST_RESULT"]).write_text(json.dumps({\n'
                    '    "executable": sys.argv[0], "arguments": sys.argv[1:],\n'
                    '    "desktop": os.environ["XDG_CURRENT_DESKTOP"]}))\n')
                recorder.chmod(0o755)
                entry = prefix / ENTRY
                if shutil.which('desktop-file-validate'):
                    subprocess.run(['desktop-file-validate', str(entry)], check=True)
                for desktop in ('KDE', 'GNOME'):
                    with self.subTest(prefix=name, desktop=desktop):
                        result = Path(directory) / 'launched.json'
                        result.unlink(missing_ok=True)
                        environment = dict(os.environ, PATH='/usr/bin:/bin',
                                           XDG_CURRENT_DESKTOP=desktop,
                                           UNITY_DESKTOP_TEST_RESULT=str(result))
                        launched = subprocess.run(['/usr/bin/python3', '-c',
                            'from gi.repository import Gio; import sys; '
                            'app = Gio.DesktopAppInfo.new_from_filename(sys.argv[1]); '
                            'assert app is not None and app.should_show(); '
                            'assert app.launch([], None)', str(entry)],
                            env=environment, capture_output=True, text=True, timeout=10)
                        self.assertEqual(launched.returncode, 0, launched.stderr)
                        deadline = time.monotonic() + 5
                        while not result.exists() and time.monotonic() < deadline:
                            time.sleep(.02)
                        self.assertTrue(result.exists(), 'The app-menu launcher did not run')
                        self.assertEqual(json.loads(result.read_text()), {
                            'executable': str(recorder), 'arguments': ['launch-gtk'], 'desktop': desktop})

    def test_staging_keeps_final_install_path(self):
        with tempfile.TemporaryDirectory(prefix='unity-desktop-staging-') as directory:
            prefix = Path('/opt/Unity Desktop')
            stage = Path(directory)
            self.install(prefix, '--destdir', str(stage))
            entry = stage / prefix.relative_to('/') / ENTRY
            self.assertIn('Exec="/opt/Unity Desktop/bin/unity-gtk"', entry.read_text())
            self.assertNotIn(directory, entry.read_text())

    def test_pinned_phone_app_launches_with_its_own_identity(self):
        with tempfile.TemporaryDirectory(prefix='unity-phone-app-launcher-') as directory:
            root = Path(directory)
            recorder = root / 'prefix $ ` literal' / 'unityctl'
            recorder.parent.mkdir()
            recorder.write_text('#!/usr/bin/python3\nimport json, os, sys\nfrom pathlib import Path\n'
                                'Path(os.environ["UNITY_DESKTOP_TEST_RESULT"]).write_text(json.dumps(sys.argv[1:]))\n')
            recorder.chmod(0o755)
            device, package = 'a' * 32, 'org.example.reader'
            with patch.dict(os.environ, XDG_DATA_HOME=directory):
                launcher = PhoneAppLauncher(device, package)
                launcher.register('Reader \\ Test', recorder, pinned=True)
                launcher.register(None, 'unityctl')  # Starting a scrcpy window refreshes its entry.
                if shutil.which('desktop-file-validate'):
                    subprocess.run(['desktop-file-validate', str(launcher.desktop)], check=True)
                for desktop in ('KDE', 'GNOME'):
                    result = root / desktop
                    env = dict(os.environ, XDG_CURRENT_DESKTOP=desktop, PATH='/usr/bin:/bin',
                               UNITY_DESKTOP_TEST_RESULT=str(result))
                    subprocess.run(['/usr/bin/python3', '-c',
                                    'from gi.repository import GioUnix; import sys; '
                                    'app = GioUnix.DesktopAppInfo.new(sys.argv[1]); '
                                    'assert app.should_show() and app.get_name() == "Reader \\\\ Test"; '
                                    'assert app.get_startup_wm_class() == sys.argv[2]; assert app.launch([], None)',
                                    launcher.desktop.name, launcher.identity], env=env, check=True, timeout=10)
                    deadline = time.monotonic() + 5
                    while not result.exists() and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertEqual(json.loads(result.read_text()), ['phone-app', device, package])
                launcher.register('Reader', recorder, pinned=False)
                launcher.register(None, recorder)
                self.assertFalse(launcher.is_pinned())

    def test_reject_unlaunchable_prefix(self):
        with tempfile.TemporaryDirectory(prefix='unity-desktop-invalid-') as directory:
            for name in ('prefix=invalid', 'prefix%invalid'):
                prefix = Path(directory) / name
                result = subprocess.run(['/usr/bin/python3', str(ROOT / 'scripts/install.py'),
                    '--component', 'gtk', '--prefix', str(prefix)], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Unsupported prefix characters', result.stderr)
                self.assertFalse(prefix.exists())


if __name__ == '__main__':
    unittest.main()
