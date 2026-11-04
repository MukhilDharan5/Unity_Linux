#!/usr/bin/env python3
"""Configure a phone's unlock credential in the current user's Secret Service keyring."""
import argparse
import getpass
import re
import subprocess
import sys

SECRET_TOOL = '/usr/bin/secret-tool'


def attributes(device):
    if not re.fullmatch('[0-9a-f]{32}', device):
        raise ValueError('Use the phone ID from unityctl list')
    return ['application', 'org.unityconnect.Unity', 'purpose', 'phone-unlock', 'device', device]


def validate(value):
    if not 1 <= len(value) <= 128 or any(not 32 <= ord(c) <= 126 for c in value):
        raise ValueError('Use a PIN or a password of 1–128 printable ASCII characters. Patterns are not supported.')
    return value


def store(device, value):
    validate(value)
    result = subprocess.run([SECRET_TOOL, 'store', '--label=Unity phone unlock', *attributes(device)],
                            input=value + '\n', text=True, capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError('Could not save to the desktop keyring. Unlock your login keyring and try again.')


def forget(device):
    result = subprocess.run([SECRET_TOOL, 'clear', *attributes(device)], capture_output=True, timeout=60)
    if result.returncode not in (0, 1):
        raise RuntimeError('Could not remove the credential from the desktop keyring')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('device')
    parser.add_argument('--forget', action='store_true')
    args = parser.parse_args()
    attributes(args.device)
    if args.forget:
        forget(args.device)
        print('Saved phone unlock credential removed.')
        return
    if not sys.stdin.isatty():
        raise RuntimeError('Run unlock-setup in your terminal so the credential can be entered privately')
    first = getpass.getpass('Phone PIN/password (stored in your desktop keyring): ')
    second = getpass.getpass('Confirm PIN/password: ')
    if first != second:
        raise ValueError('Credentials do not match; nothing saved')
    store(args.device, first)
    print('Saved in the desktop keyring. unityctl unlock will make one attempt using this credential.')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        # Fixed messages only; never include subprocess arguments, input or output.
        print(str(error) if isinstance(error, (ValueError, RuntimeError)) else 'Desktop keyring operation failed.', file=sys.stderr)
        sys.exit(1)
