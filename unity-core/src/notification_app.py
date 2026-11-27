"""Launch an installed desktop entry or a known web counterpart."""
import os
import re
import sys
from urllib.parse import urlsplit

from gi.repository import Gio, GLib


# Android package IDs identify web destinations. Notification text supplies neither URLs nor arguments.
WHATSAPP = (
    ('io.github.mimbrero.WhatsAppDesktop', 'io.github.eneshecan.WhatsAppForLinux', 'com.rtosta.zapzap'),
    'https://web.whatsapp.com/',
)
COUNTERPARTS = {
    'com.whatsapp': WHATSAPP,
    'com.whatsapp.w4b': WHATSAPP,
    'com.google.android.apps.youtube.music': (
        ('app.ytmdesktop.ytmdesktop', 'com.github.th_ch.youtube-music'), 'https://music.youtube.com/',
    ),
    'com.google.android.youtube': ((), 'https://www.youtube.com/'),
    'com.google.android.apps.messaging': ((), 'https://messages.google.com/web/'),
    'com.android.chrome': (('com.google.Chrome', 'google-chrome', 'google-chrome-stable'), None),
    'org.telegram.messenger': (('org.telegram.desktop', 'telegramdesktop'), 'https://web.telegram.org/'),
    'org.thoughtcrime.securesms': (('org.signal.Signal', 'signal-desktop'), None),
    'com.spotify.music': (('com.spotify.Client', 'spotify'), 'https://open.spotify.com/'),
    'com.discord': (('com.discordapp.Discord', 'discord'), 'https://discord.com/app'),
    'com.Slack': (('com.slack.Slack', 'slack'), 'https://app.slack.com/'),
    'com.microsoft.teams': (('com.microsoft.Teams', 'teams-for-linux'), 'https://teams.microsoft.com/'),
    'org.mozilla.firefox': (('org.mozilla.firefox', 'firefox'), None),
    'com.brave.browser': (('com.brave.Browser', 'brave-browser'), None),
    'com.microsoft.emmx': (('com.microsoft.Edge', 'microsoft-edge'), None),
    'com.google.android.gm': ((), 'https://mail.google.com/'),
    'com.google.android.apps.docs': ((), 'https://drive.google.com/'),
    'com.google.android.apps.docs.editors.docs': ((), 'https://docs.google.com/document/'),
    'com.google.android.apps.docs.editors.sheets': ((), 'https://docs.google.com/spreadsheets/'),
    'com.google.android.calendar': ((), 'https://calendar.google.com/'),
    'com.google.android.apps.photos': ((), 'https://photos.google.com/'),
    'com.google.android.apps.maps': ((), 'https://www.google.com/maps'),
    'com.microsoft.office.outlook': ((), 'https://outlook.live.com/'),
    'com.microsoft.skydrive': ((), 'https://onedrive.live.com/'),
    'com.dropbox.android': (('com.dropbox.Client', 'dropbox'), 'https://www.dropbox.com/'),
    'notion.id': ((), 'https://www.notion.so/'),
    'com.todoist': (('com.todoist.Todoist', 'todoist'), 'https://app.todoist.com/'),
    'com.trello': ((), 'https://trello.com/'),
    'com.figma.mirror': ((), 'https://www.figma.com/'),
    'us.zoom.videomeetings': (('us.zoom.Zoom', 'Zoom'), 'https://zoom.us/'),
    'com.github.android': ((), 'https://github.com/'),
    'com.reddit.frontpage': ((), 'https://www.reddit.com/'),
    'com.instagram.android': ((), 'https://www.instagram.com/'),
    'com.facebook.katana': ((), 'https://www.facebook.com/'),
    'com.facebook.orca': ((), 'https://www.messenger.com/'),
    'com.linkedin.android': ((), 'https://www.linkedin.com/'),
    'com.pinterest': ((), 'https://www.pinterest.com/'),
    'com.twitter.android': ((), 'https://x.com/'),
    'com.zhiliaoapp.musically': ((), 'https://www.tiktok.com/'),
    'tv.twitch.android.app': ((), 'https://www.twitch.tv/'),
    'com.netflix.mediaclient': ((), 'https://www.netflix.com/'),
    'com.amazon.avod.thirdpartyclient': ((), 'https://www.primevideo.com/'),
    'com.soundcloud.android': ((), 'https://soundcloud.com/'),
    'deezer.android.app': ((), 'https://www.deezer.com/'),
}


class LaunchContext(Gio.AppLaunchContext):
    def do_get_startup_notify_id(self, info, files):
        return os.environ.get('XDG_ACTIVATION_TOKEN')


def app_urls(app):
    """Read launch destinations; launch the desktop entry itself, never its parsed command."""
    values = []
    for key in ('URL', 'X-WebApp-URL', 'X-WebApp-Url', 'X-GNOME-WebApp-URL'):
        value = app.get_string(key)
        if value:
            values.append(value)
    try:
        _, args = GLib.shell_parse_argv(app.get_commandline() or '')
    except GLib.Error:
        return values
    for arg in args[1:]:
        if arg.startswith(('https://', 'http://')):
            values.append(arg)
        elif arg.startswith(('--app=', '--app-url=')):
            values.append(arg.split('=', 1)[1])
    return values


def web_match(installed, counterpart):
    try:
        installed, counterpart = urlsplit(installed), urlsplit(counterpart)
        def host(url):
            return (url.hostname or '').lower().removeprefix('www.')
        if (installed.scheme != 'https' or installed.username or installed.password
                or installed.port not in (None, 443) or host(installed) != host(counterpart)):
            return False
        path = counterpart.path.rstrip('/')
        return installed.path.rstrip('/') == path or installed.path.startswith(path + '/')
    except ValueError:
        return False


def app_name(name):
    # Conventional launcher suffixes are not different apps (e.g. "WhatsApp Web").
    name = re.sub(r'(?:\s+|\s*[\[(])(?:web(?:\s+app)?|desktop|pwa)[)\]]?\s*$', '',
                  name.strip(), flags=re.IGNORECASE)
    return ''.join(c for c in name.casefold() if c.isalnum())


def resolve(action, package, name):
    desktop_ids, web = COUNTERPARTS.get(package, ((), None))
    context = LaunchContext()
    apps = {app.get_id(): app for app in Gio.AppInfo.get_all() if app.should_show()}

    def open_app(app):
        if app is None:
            return False
        if action == 'check':
            return True
        try:
            return app.launch([], context)
        except GLib.Error:
            return False

    if any(open_app(apps.pop(f'{desktop_id}.desktop', None)) for desktop_id in (package, *desktop_ids)):
        return True
    # Browser-generated IDs are opaque, and web-app names can differ from the phone label.
    # Match their installed URL scope so Docs/Sheets or YouTube/Music stay distinct.
    if web:
        matches = [app for app in apps.values() if any(web_match(url, web) for url in app_urls(app))]
        matches.sort(key=lambda app: (app.get_name().strip().casefold() != name.casefold(), app.get_id()))
        for app in matches:
            apps.pop(app.get_id(), None)
            if open_app(app):
                return True
    if name:
        matches = [app for app in apps.values() if app.get_name().strip().casefold() == name.casefold()]
        if len(matches) == 1 and open_app(matches[0]):
            return True
        label = app_name(name)
        matches = [app for app in apps.values() if label and app_name(app.get_name()) == label]
        if len(matches) == 1 and open_app(matches[0]):
            return True
    try:
        if action == 'check':
            return bool(web and Gio.AppInfo.get_default_for_uri_scheme('https'))
        return bool(web and Gio.AppInfo.launch_default_for_uri(web, context))
    except GLib.Error:
        return False


if __name__ == '__main__':
    sys.exit(0 if resolve(*sys.argv[1:]) else 1)
