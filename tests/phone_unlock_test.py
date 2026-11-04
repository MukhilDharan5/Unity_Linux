#!/usr/bin/env python3
"""Validate secret-tool use without accessing the real login keyring."""
import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

FILE = Path(__file__).resolve().parents[1] / 'unity-screen/phone-unlock.py'
spec = importlib.util.spec_from_file_location('unlock', FILE)
unlock = importlib.util.module_from_spec(spec); spec.loader.exec_module(unlock)


class KeyringTest(unittest.TestCase):
    def test_credential_only_crosses_stdin_and_device_scopes_the_key(self):
        secret = '12$()34'
        device = 'a' * 32
        with patch.object(unlock.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            unlock.store(device, secret)
            args, kwargs = run.call_args
            self.assertNotIn(secret, ' '.join(args[0]))
            self.assertEqual(kwargs['input'], secret + '\n')
            self.assertEqual(args[0][-2:], ['device', device])
            self.assertIn('phone-unlock', args[0])
            unlock.forget(device)
            self.assertEqual(run.call_args.args[0][1], 'clear')
            self.assertNotIn('input', run.call_args.kwargs)

    def test_invalid_credentials_are_not_submitted_to_keyring(self):
        with patch.object(unlock.subprocess, 'run') as run:
            for value in ['', 'a\nb', 'a' * 129, 'தமிழ்']:
                with self.assertRaises(ValueError): unlock.store('a' * 32, value)
            run.assert_not_called()
        with self.assertRaises(ValueError): unlock.attributes('../path')

    def test_keyring_errors_never_echo_secret_or_subprocess_output(self):
        secret = 'do-not-echo'
        with patch.object(unlock.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, secret, secret)):
            with self.assertRaises(RuntimeError) as error: unlock.store('a' * 32, secret)
            self.assertNotIn(secret, str(error.exception))


if __name__ == '__main__': unittest.main()
