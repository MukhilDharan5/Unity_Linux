"""Share phone app launcher registration between Unity GTK and scrcpy."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import tempfile


def xdg_home(variable, default):
    path = Path(os.environ.get(variable, ''))
    return path if path.is_absolute() else Path.home() / default


def app_name(name, package):
    return re.sub(r'[\x00-\x1f\x7f]', '', name)[:128].strip() or package


def desktop_string(value):
    return value.replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')


def desktop_exec_arg(value):
    quoted = ''.join('\\' + c if c in '"`$\\' else c for c in str(value))
    return '"' + quoted.replace('%', '%%') + '"'


def replace_file(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.unity-', delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class PhoneAppLauncher:
    def __init__(self, device, package):
        if not re.fullmatch('[0-9a-f]{32}', device) or len(package) > 255 or not re.fullmatch(
            r'[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*', package
        ):
            raise ValueError('Invalid phone app or device')
        self.device, self.package = device, package
        self.identity = 'org.unityconnect.PhoneApp.' + hashlib.sha256(f'{device}:{package}'.encode()).hexdigest()[:24]
        self.cache = xdg_home('XDG_CACHE_HOME', '.cache') / 'unity/phone-apps' / device
        data = xdg_home('XDG_DATA_HOME', '.local/share')
        self.desktop = data / 'applications' / (self.identity + '.desktop')
        self.icon = data / 'icons/hicolor/64x64/apps' / (self.identity + '.png')
        self.lock = data / 'unity/phone-app-launchers.lock'

    def read_entry(self):
        try:
            return self.desktop.read_text(encoding='utf-8')
        except (FileNotFoundError, UnicodeError):
            return ''

    def is_pinned(self):
        return 'NoDisplay=false' in self.read_entry().split('\n')

    def cached_icon(self):
        try:
            with (self.cache / (self.package + '.png')).open('rb') as icon:
                raw = icon.read(24577)
        except OSError:
            return None
        if (24 <= len(raw) <= 24576 and raw.startswith(b'\x89PNG\r\n\x1a\n') and raw[12:16] == b'IHDR' and
                int.from_bytes(raw[16:20], 'big') == int.from_bytes(raw[20:24], 'big') == 64):
            return raw
        return None

    def register(self, name, unityctl=None, *, pinned=None, icon=None):
        self.lock.parent.mkdir(parents=True, exist_ok=True)
        with self.lock.open('a') as lock:
            # GTK and the daemon's scrcpy bridge share this file. Keep an
            # explicit pin or unpin intact across concurrent window launches.
            fcntl.flock(lock, fcntl.LOCK_EX)
            current = self.read_entry()
            lines = current.split('\n')
            if pinned is None:
                pinned = 'NoDisplay=false' in lines
                if unityctl is None and not pinned:
                    return
                command_line = next((line for line in lines if line.startswith('Exec=')), '') if pinned else ''
            else:
                command_line = ''
            if icon is not None:
                self.icon.parent.mkdir(parents=True, exist_ok=True)
                replace_file(self.icon, icon)
            icon_name = str(self.icon) if self.icon.is_file() else 'application-x-executable'
            if name is not None:
                name_line = 'Name=' + desktop_string(app_name(name, self.package))
            else:
                name_line = next((line for line in lines if line.startswith('Name=')), 'Name=' + self.package)
            if not command_line:
                command = ' '.join(desktop_exec_arg(arg) for arg in (unityctl or 'unityctl', 'phone-app', self.device, self.package))
                command_line = 'Exec=' + desktop_string(command)
            desktop = (f'[Desktop Entry]\nType=Application\n{name_line}\n'
                       f'Icon={desktop_string(icon_name)}\n{command_line}\n'
                       f'NoDisplay={str(not pinned).lower()}\nTerminal=false\nCategories=Utility;\n'
                       f'StartupWMClass={self.identity}\n')
            if desktop != current:
                self.desktop.parent.mkdir(parents=True, exist_ok=True)
                replace_file(self.desktop, desktop.encode())
