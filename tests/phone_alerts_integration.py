#!/usr/bin/env python3
"""Real TLS events and native desktop push notifications on a private bus."""
import json
import os
import time
import unittest
import clipboard_integration as clipboard
import integration as h
from fake_notifications import FakeNotifications
from gi.repository import GLib

class PhoneAlerts(h.Integration):
    def test_end_to_end(self):
        info=json.loads(self.cli('discover').stdout)
        peer=h.Peer(self.port,info['fingerprint']); self.cli('pair',h.DEVICE)
        secret=peer.read()['secret']; peer.close()
        peer=h.Peer(self.port,info['fingerprint'],secret)
        def notice(count): return h.wait_for(lambda:self.notices.items[count-1] if len(self.notices.items)>=count else None)
        def event(id,text='Hello <b>தமிழ்</b> & welcome',**extra):
            data={'id':id,'app':'test.chat','app_name':'Chat','title':'Alex','text':text,'timestamp':int(time.time()*1000),'actions':[],'removed':False,'alert':True}
            data.update(extra);peer.event('notifications',data);return data
        # A reconnect/list snapshot populates app state without historical popups.
        quiet=event('old',alert=False,sms_id='41');time.sleep(.15);self.assertEqual(self.notices.items,[])
        legacy=dict(quiet,id='legacy-old',timestamp=1);legacy.pop('alert')
        peer.event('notifications',legacy);time.sleep(.1);self.assertEqual(self.notices.items,[])
        posted=event('new');first=notice(1)
        self.assertEqual(first['title'],'Chat · Alex')
        self.assertIn('&lt;b&gt;தமிழ்&lt;/b&gt; &amp;',first['body'])
        self.assertEqual(first['hints']['category'],'im.received')
        self.assertEqual(first['actions'],['default','Open app','open','Open app','unity','Open in Unity'])
        peer.event('notifications',posted);time.sleep(.15);self.assertEqual(len(self.notices.items),1)
        posted.update(text='Updated message',timestamp=posted['timestamp']+1);peer.event('notifications',posted)
        second=notice(2);self.assertEqual(second['replaces'],first['id']);self.assertTrue(second['hints']['suppress-sound'])
        peer.event('notifications',dict(posted,removed=True));h.wait_for(lambda:second['id'] in self.notices.closed)
        # Incoming SMS works with mirroring disabled and never alerts on reports/revisions.
        self.cli('feature',h.DEVICE,'notifications','--disable')
        event('blocked');peer.event('sms',{'revision':1})
        peer.event('sms',{'revision':2,'message_id':'ab'*16,'state':'delivered'})
        time.sleep(.15);self.assertEqual(len(self.notices.items),2)
        sms={'revision':3,'incoming':{'id':'41','address':'+15550123','body':'New SMS <test>','timestamp':int(time.time()*1000)}}
        peer.event('sms',sms);third=notice(3)
        self.assertEqual(third['title'],'SMS · +15550123');self.assertIn('&lt;test&gt;',third['body'])
        peer.event('sms',sms);time.sleep(.15);self.assertEqual(len(self.notices.items),3)
        # The same exact inbox row from the SMS-app mirror replaces, not duplicates.
        self.cli('feature',h.DEVICE,'notifications')
        mirror=event('sms-app',text='New SMS <test>',sms_id='41',app='test.sms',app_name='Messages')
        fourth=notice(4);self.assertEqual(fourth['replaces'],third['id'])
        peer.event('sms',sms);time.sleep(.15);self.assertEqual(len(self.notices.items),4)
        peer.event('notifications',dict(mirror,removed=True));h.wait_for(lambda:fourth['id'] in self.notices.closed)
        # Independent messages with equal text have distinct row IDs and both push.
        sms['incoming']['id']='42';peer.event('sms',sms);fifth=notice(5)
        sms['incoming']['id']='43';peer.event('sms',sms);sixth=notice(6)
        self.assertEqual(fifth['replaces'],0);self.assertEqual(sixth['replaces'],0)
        self.cli('feature',h.DEVICE,'sms','--disable')
        h.wait_for(lambda:all(n['id'] in self.notices.closed for n in (fifth,sixth)))
        sms['incoming']['id']='44';peer.event('sms',sms);time.sleep(.15);self.assertEqual(len(self.notices.items),6)
        self.cli('feature',h.DEVICE,'sms')
        self.notices.dismiss(fifth['id']);peer.event('sms',dict(sms,incoming=dict(sms['incoming'],id='42')))
        time.sleep(.15);self.assertEqual(len(self.notices.items),6)
        # Disconnect removes mirrored private popups, and reconnect snapshots stay quiet.
        event('disconnect');seventh=notice(7);peer.close()
        h.wait_for(lambda:seventh['id'] in self.notices.closed)
        peer=h.Peer(self.port,info['fingerprint'],secret)
        peer.event('notifications',dict(posted,alert=False,removed=False));time.sleep(.15);self.assertEqual(len(self.notices.items),7)
        # No desktop server must not break the phone transport; later new posts recover.
        self.notices.available=False;event('unavailable');h.wait_for(lambda:self.notices.unavailable_queries)
        peer.send({'type':'ping'});self.assertEqual(peer.read()['type'],'pong')
        self.notices.close();type(self).notices=FakeNotifications()
        event('restored');self.assertEqual(notice(1)['title'],'Chat · Alex')
        peer.close()


class NotificationActions(clipboard.ClipboardIntegration):
    @classmethod
    def start_daemon(cls):
        cls.launch_log = cls.dir / 'launched.json'
        launcher = cls.dir / 'launch-test-app'
        launcher.write_text('''#!/usr/bin/python3
import json, os, sys
from pathlib import Path
Path(os.environ['UNITY_TEST_LAUNCH_LOG']).write_text(json.dumps({
    'args': sys.argv[1:], 'activation': os.environ.get('XDG_ACTIVATION_TOKEN')
}))
''')
        launcher.chmod(0o755)
        apps = cls.dir / 'data/applications'
        apps.mkdir(parents=True, exist_ok=True)
        (apps / 'test.counterpart.desktop').write_text(
            f'[Desktop Entry]\nType=Application\nName=Desktop Counterpart\n'
            f'Exec={launcher} native\nStartupNotify=true\n')
        (apps / 'test.browser.desktop').write_text(
            f'[Desktop Entry]\nType=Application\nName=Test Browser\n'
            f'Exec={launcher} web %u\nMimeType=x-scheme-handler/https;\nStartupNotify=true\n')
        config = cls.dir / 'config'
        config.mkdir(exist_ok=True)
        (config / 'mimeapps.list').write_text('[Default Applications]\nx-scheme-handler/https=test.browser.desktop;\n')
        previous = dict(os.environ)
        try:
            os.environ.update(XDG_DATA_HOME=str(apps.parent), XDG_DATA_DIRS=str(cls.dir / 'empty'),
                              XDG_CONFIG_HOME=str(config), UNITY_TEST_LAUNCH_LOG=str(cls.launch_log))
            super().start_daemon()
        finally:
            os.environ.clear()
            os.environ.update(previous)

    def test_end_to_end(self):
        manager = 'org.unityconnect.Manager1'
        with self.assertRaises(GLib.Error):
            self.call(self.bus, h.MANAGER, manager, 'SetNotificationCodeCopy', '(b)', (True,))
        name = self.call(self.bus, h.MANAGER, manager, 'RequestAccess', '(sas)', ('Test', ['read', 'control']))
        self.cli('authorize', name)
        self.assertFalse(self.call(self.bus, h.MANAGER, manager, 'NotificationCodeCopy'))

        info = json.loads(self.cli('discover').stdout)
        peer = h.Peer(self.port, info['fingerprint'])
        self.cli('pair', h.DEVICE)
        secret = peer.read()['secret']
        peer.close()
        peer = h.Peer(self.port, info['fingerprint'], secret, automatic_clipboard=False)
        self.addCleanup(peer.close)

        def event(id, text, app='test.counterpart', name='Desktop Counterpart', alert=True):
            peer.event('notifications', {'id': id, 'app': app, 'app_name': name, 'title': 'Phone alert',
                'text': text, 'timestamp': int(time.time()*1000), 'removed': False, 'alert': alert})

        def popup(count):
            return h.wait_for(lambda: self.notices.items[count - 1] if len(self.notices.items) >= count else None)

        def clicked(alert, expected, token):
            self.launch_log.unlink(missing_ok=True)
            self.notices.token(alert['id'], token)
            self.notices.action(alert['id'])
            h.wait_for(lambda: self.launch_log.exists() and self.launch_log.stat().st_size)
            self.assertEqual(json.loads(self.launch_log.read_text()), {'args': expected, 'activation': token})

        event('manual', 'Verification code: 006821.')
        manual = popup(1)
        self.assertIn('copy-code', manual['actions'])
        self.assertFalse(self.clipboard.exists())
        clicked(manual, ['native'], 'activation-native')
        self.notices.action(manual['id'], 'copy-code')
        h.wait_for(lambda: self.clipboard.exists() and self.clipboard.read_text() == '006821')
        time.sleep(.2)
        self.assert_no_echo(peer)

        self.call(self.bus, h.MANAGER, manager, 'SetNotificationCodeCopy', '(b)', (True,))
        self.assertTrue(self.call(self.bus, h.MANAGER, manager, 'NotificationCodeCopy'))
        self.assertTrue(json.loads((self.state / 'notification-code-copy.json').read_text()))
        unchanged = self.clipboard.stat().st_mtime_ns
        event('quiet', 'OTP: 345678', alert=False)
        event('plain', 'Call me at 123456.', app='test.android', name='Desktop Counterpart')
        plain = popup(2)
        self.assertNotIn('copy-code', plain['actions'])
        self.assertEqual(self.clipboard.stat().st_mtime_ns, unchanged)
        clicked(plain, ['native'], 'activation-name')

        event('whatsapp', 'Your WhatsApp code is 123-456. https://example.test/untrusted',
              app='com.whatsapp', name='WhatsApp')
        whatsapp = popup(3)
        clicked(whatsapp, ['web', 'https://web.whatsapp.com/'], 'activation-web')
        h.wait_for(lambda: self.clipboard.read_text() == '123456')
        event('whatsapp', 'Your WhatsApp code is 123-456. Do not share it.',
              app='com.whatsapp', name='WhatsApp')
        popup(4)
        copied = self.clipboard.stat().st_mtime_ns
        time.sleep(.2)
        self.assertEqual(self.clipboard.stat().st_mtime_ns, copied)
        self.assert_no_echo(peer)

        event('music', 'Now playing', app='com.google.android.apps.youtube.music', name='YouTube Music')
        clicked(popup(5), ['web', 'https://music.youtube.com/'], 'activation-music')

        # Automatic copying works without an alert server or button capabilities.
        self.notices.available = False
        peer.event('sms', {'revision': 1, 'incoming': {'id': '56', 'address': 'Example',
            'body': 'G-654321 is your verification code.', 'timestamp': int(time.time()*1000)}})
        h.wait_for(lambda: self.clipboard.read_text() == '654321')
        time.sleep(.2)
        self.assert_no_echo(peer)
        self.set_clipboard('ordinary text')
        self.expect_clipboard(peer, 'ordinary text')


if __name__=='__main__':unittest.main(verbosity=2)
