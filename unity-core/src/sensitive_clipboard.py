"""Own a sensitive X11 selection until another application replaces it."""
import sys

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, GLib, Gtk

Gtk.init()
display = Gdk.Display.get_default()
if display is None:
    sys.exit(1)
text = sys.stdin.buffer.read().decode('utf-8')
clipboard = display.get_clipboard()
content = Gdk.ContentProvider.new_union([
    Gdk.ContentProvider.new_for_value(text),
    Gdk.ContentProvider.new_for_bytes('x-kde-passwordManagerHint', GLib.Bytes.new(b'secret')),
])
if not clipboard.set_content(content):
    sys.exit(1)

loop = GLib.MainLoop()


def changed(selection):
    if not selection.is_local():
        loop.quit()


clipboard.connect('changed', changed)
print('1', flush=True)
loop.run()
