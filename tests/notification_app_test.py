#!/usr/bin/env python3
"""Resolve real desktop entries without launching the user's apps or browser."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
RESOLVER = ROOT / 'unity-core/src/notification_app.py'
spec = importlib.util.spec_from_file_location('notification_app', RESOLVER)
resolver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resolver)


def quote(value):
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$') + '"'


class InstalledApps(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='unity-app-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.apps = self.root / 'data/applications'
        self.apps.mkdir(parents=True)
        config = self.root / 'config'
        config.mkdir()
        self.log = self.root / 'launched.json'
        self.launcher = self.root / 'launcher with spaces.py'
        self.launcher.write_text('''import json, os, sys
from pathlib import Path
Path(os.environ['UNITY_TEST_LAUNCH_LOG']).write_text(json.dumps({
    'args': sys.argv[1:], 'activation': os.environ.get('XDG_ACTIVATION_TOKEN')
}))
''')
        self.env = dict(os.environ, XDG_DATA_HOME=str(self.apps.parent), XDG_CONFIG_HOME=str(config),
                        XDG_DATA_DIRS=str(self.root / 'empty'), UNITY_TEST_LAUNCH_LOG=str(self.log),
                        XDG_ACTIVATION_TOKEN='test-activation')
        self.desktop('test.browser', 'Test Browser', ['browser', '%u'],
                     'MimeType=x-scheme-handler/https;\n')
        (config / 'mimeapps.list').write_text(
            '[Default Applications]\nx-scheme-handler/https=test.browser.desktop;\n')

    def desktop(self, id, name, args, extra=''):
        command = ' '.join(value if value == '%u' else quote(value)
                           for value in [sys.executable, str(self.launcher), *args])
        path = self.apps / (id + '.desktop')
        path.write_text(f'[Desktop Entry]\nType=Application\nName={name}\nExec={command}\n'
                        f'StartupNotify=true\n{extra}')
        return path

    def launch(self, package, name):
        self.log.unlink(missing_ok=True)
        checked = subprocess.run([sys.executable, RESOLVER, 'check', package, name], env=self.env,
                                 capture_output=True, text=True, timeout=5)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertFalse(self.log.exists(), 'Availability checks must not launch apps')
        opened = subprocess.run([sys.executable, RESOLVER, 'open', package, name], env=self.env,
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        end = time.monotonic() + 3
        while time.monotonic() < end:
            try:
                result = json.loads(self.log.read_text())
                self.assertEqual(result['activation'], 'test-activation')
                return result['args']
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(.02)
        self.fail('Desktop entry was not launched')

    def test_firefox_webapp_preserves_profile_and_container(self):
        args = ['-taskbar-tab', 'opaque-id', '-new-window', 'https://web.whatsapp.com/?source=pwa',
                '-profile', '/test/profile with spaces', '-container', '2']
        self.desktop('org.mozilla.firefox.webapp-opaque', 'WhatsApp Web', args)
        self.assertEqual(self.launch('com.whatsapp', 'WhatsApp'), args)
        self.assertEqual(self.launch('com.whatsapp.w4b', 'WhatsApp Business'), args)

    def test_every_known_web_counterpart_prefers_its_installed_launcher(self):
        for package, (_, url) in resolver.COUNTERPARTS.items():
            if url is None:
                continue
            with self.subTest(package=package):
                # Arbitrary names and IDs exercise URL discovery, not the name fallback.
                app = self.desktop('browser.opaque-webapp', 'My installed workspace', ['--app=' + url])
                self.assertEqual(self.launch(package, 'Phone app'), ['--app=' + url])
                app.unlink()

    def test_explicit_native_app_takes_priority(self):
        self.desktop('browser.opaque', 'WhatsApp Web', ['--app=https://web.whatsapp.com/'])
        self.desktop('com.rtosta.zapzap', 'ZapZap', ['native'])
        self.assertEqual(self.launch('com.whatsapp', 'WhatsApp'), ['native'])

    def test_matching_url_metadata_and_generic_unknown_app_names(self):
        self.desktop('metadata.app', 'Personal inbox', ['metadata'], 'X-WebApp-URL=https://mail.google.com/mail/u/0/\n')
        self.assertEqual(self.launch('com.google.android.gm', 'Gmail'), ['metadata'])
        self.desktop('opaque.custom', 'Custom Notes (Web App)', ['custom'])
        self.assertEqual(self.launch('test.custom.notes', 'Custom Notes'), ['custom'])

    def test_chromium_app_id_launcher_can_match_a_name(self):
        args = ['--profile-directory=Profile 2', '--app-id=opaque']
        self.desktop('chrome-opaque-Profile_2', 'WhatsApp Web', args)
        self.assertEqual(self.launch('com.whatsapp', 'WhatsApp'), args)

    def test_same_domain_apps_and_subdomains_remain_distinct(self):
        self.desktop('browser.sheets', 'My tables', ['--app=https://docs.google.com/spreadsheets/u/0/'])
        self.desktop('browser.music', 'My music', ['--app=https://music.youtube.com/'])
        self.desktop('browser.maps', 'My maps', ['--app=https://www.google.com/maps/'])
        self.assertEqual(self.launch('com.google.android.apps.docs.editors.docs', 'Google Docs'),
                         ['browser', 'https://docs.google.com/document/'])
        self.assertEqual(self.launch('com.google.android.apps.docs.editors.sheets', 'Sheets'),
                         ['--app=https://docs.google.com/spreadsheets/u/0/'])
        self.assertEqual(self.launch('com.google.android.youtube', 'YouTube'),
                         ['browser', 'https://www.youtube.com/'])
        self.assertEqual(self.launch('com.google.android.apps.maps', 'Maps'),
                         ['--app=https://www.google.com/maps/'])

    def test_hidden_and_unrelated_apps_do_not_capture_handoff(self):
        self.desktop('browser.hidden', 'WhatsApp', ['--app=https://web.whatsapp.com/'], 'NoDisplay=true\n')
        self.desktop('browser.unrelated', 'Unrelated', ['--app=https://web.whatsapp.com.evil.test/'])
        self.desktop('browser.baduser', 'Wrong site', ['--app=https://web.whatsapp.com@evil.test/'])
        self.assertEqual(self.launch('com.whatsapp', 'WhatsApp'), ['browser', 'https://web.whatsapp.com/'])

    def test_multiple_webapps_select_consistently_and_browser_is_last(self):
        self.desktop('browser.z', 'My chat', ['--app=https://web.whatsapp.com/'])
        self.desktop('browser.a', 'My chat', ['--app=https://web.whatsapp.com/'])
        self.assertEqual(self.launch('com.whatsapp', 'WhatsApp'), ['--app=https://web.whatsapp.com/'])
        for entry in self.apps.glob('browser.*.desktop'):
            entry.unlink()
        self.assertEqual(self.launch('com.whatsapp', 'WhatsApp'), ['browser', 'https://web.whatsapp.com/'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
