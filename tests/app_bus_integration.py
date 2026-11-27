#!/usr/bin/env python3
"""Exercise local app grants and routing through the running daemon and CLI."""
from concurrent.futures import ThreadPoolExecutor
import os
import unittest

from gi.repository import Gio, GLib
import integration as h

PATH = '/org/unityconnect/Apps'
INTERFACE = 'org.unityconnect.AppBus1'
MANAGER = 'org.unityconnect.Manager1'
ALPHA = 'org.unityconnect.test.alpha'
BETA = 'org.unityconnect.test.beta'
GAMMA = 'org.unityconnect.test.gamma'


class AppBusIntegration(h.Integration):
    def client(self):
        bus = Gio.DBusConnection.new_for_address_sync(os.environ['DBUS_SESSION_BUS_ADDRESS'],
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.addCleanup(lambda: None if bus.is_closed() else bus.close_sync(None))
        return bus

    def app(self, bus, method, signature='()', args=()):
        return bus.call_sync(h.BUS, PATH, INTERFACE, method, GLib.Variant(signature, args),
            None, Gio.DBusCallFlags.NONE, 15000, None).unpack()

    def request(self, bus, app_id, scopes=('apps',)):
        return self.call(bus, h.MANAGER, MANAGER, 'RequestAccess', '(sas)', (app_id, list(scopes)))

    def register(self, bus, app_id):
        self.cli('authorize', self.request(bus, app_id))
        self.app(bus, 'Register')

    def assert_error(self, name, call, *args):
        with self.assertRaises(GLib.Error) as error:
            call(*args)
        self.assertEqual(Gio.DBusError.get_remote_error(error.exception), 'org.unityconnect.Error.' + name)

    def watch(self, bus):
        signals = []
        subscription = bus.signal_subscribe(h.BUS, INTERFACE, 'InboxChanged', PATH, None,
            Gio.DBusSignalFlags.NONE, lambda *args: signals.append(args[5].unpack()))
        self.addCleanup(bus.signal_unsubscribe, subscription)
        return signals

    def wait_for_signal(self, signals):
        def signaled():
            context = GLib.MainContext.default()
            while context.iteration(False):
                pass
            return bool(signals)

        h.wait_for(signaled)
        self.assertEqual(signals.pop(0), ())

    def test_end_to_end(self):
        alpha, beta, gamma = self.client(), self.client(), self.client()
        self.assert_error('InvalidArgument', self.request, alpha, 'Invalid app ID')
        self.assert_error('NotAuthorized', self.app, alpha, 'Register')
        self.request(alpha, ALPHA)
        self.assert_error('NotAuthorized', self.app, alpha, 'Register')
        self.assert_error('NotAuthorized', self.call, alpha, h.MANAGER, MANAGER,
                          'ApproveAccess', '(sb)', (alpha.get_unique_name(), True))
        self.register(alpha, ALPHA)
        self.app(alpha, 'Register')
        self.assert_error('NotAuthorized', self.call, alpha, h.MANAGER, MANAGER, 'Diagnostics')
        self.assert_error('NotAuthorized', self.call, alpha, h.MANAGER, MANAGER, 'StartDiscovery', '(u)', (5,))
        self.cli('authorize', self.request(gamma, GAMMA, ('read', 'control')))
        self.assert_error('NotAuthorized', self.app, gamma, 'Register')
        self.register(gamma, GAMMA)
        self.register(beta, BETA)
        duplicate = self.client()
        self.cli('authorize', self.request(duplicate, BETA))
        self.assert_error('Busy', self.app, duplicate, 'Register')
        self.assert_error('NotAuthorized', self.app, duplicate, 'Receive')
        self.assertEqual(self.app(alpha, 'ListApps'), ([ALPHA, BETA, GAMMA],))

        alpha_signals, beta_signals, gamma_signals = (self.watch(bus) for bus in (alpha, beta, gamma))
        self.app(alpha, 'SendInfo', '(sss)', (BETA, 'context.changed', '{"title":"Café"}'))
        self.wait_for_signal(beta_signals)
        self.assertEqual(alpha_signals, [])
        self.assertEqual(gamma_signals, [])
        self.assertEqual(self.app(gamma, 'Receive'), ([],))
        self.assertEqual(self.app(beta, 'Receive'), ([(ALPHA, 'context.changed', '{"title":"Café"}', '')],))
        self.app(beta, 'SendInfo', '(sss)', (ALPHA, 'context.ready', 'true'))
        self.wait_for_signal(alpha_signals)
        self.assertEqual(self.app(alpha, 'Receive'), ([(BETA, 'context.ready', 'true', '')],))

        with ThreadPoolExecutor(max_workers=2) as workers:
            alpha_result = workers.submit(self.app, alpha, 'Call', '(sss)', (BETA, 'context.get', '{}'))
            beta_result = workers.submit(self.app, beta, 'Call', '(sss)', (ALPHA, 'context.pause', 'null'))
            self.wait_for_signal(beta_signals)
            self.wait_for_signal(alpha_signals)
            (sender, name, data, alpha_request), = self.app(beta, 'Receive')[0]
            self.assertEqual((sender, name, data), (ALPHA, 'context.get', '{}'))
            (sender, name, data, beta_request), = self.app(alpha, 'Receive')[0]
            self.assertEqual((sender, name, data), (BETA, 'context.pause', 'null'))
            self.assertTrue(alpha_request)
            self.assertNotEqual(alpha_request, beta_request)
            self.assert_error('NotAuthorized', self.app, gamma, 'Reply', '(sbs)', (alpha_request, True, '{}'))
            self.assert_error('InvalidArgument', self.app, beta, 'Reply', '(sbs)', (alpha_request, True, 'bad'))
            self.app(beta, 'Reply', '(sbs)', (alpha_request, True, '{"active":true}'))
            self.app(alpha, 'Reply', '(sbs)', (beta_request, False, '{"error":"unsupported"}'))
            self.assertEqual(alpha_result.result(2), (True, '{"active":true}'))
            self.assertEqual(beta_result.result(2), (False, '{"error":"unsupported"}'))
            self.assert_error('InvalidArgument', self.app, beta, 'Reply', '(sbs)', (alpha_request, True, '{}'))

        for topic, payload in [('', '{}'), ('bad topic', '{}'), ('info', 'invalid json'),
                               ('info', '"' + 'é' * 8192 + '"')]:
            self.assert_error('InvalidArgument', self.app, alpha, 'SendInfo', '(sss)', (BETA, topic, payload))
        for n in range(16):
            self.app(alpha, 'SendInfo', '(sss)', (BETA, 'info', str(n)))
        self.assert_error('Busy', self.app, alpha, 'SendInfo', '(sss)', (BETA, 'info', '16'))
        self.assertEqual([item[2] for item in self.app(beta, 'Receive')[0]], [str(n) for n in range(16)])
        self.app(alpha, 'SendInfo', '(sss)', (BETA, 'info', '16'))
        self.assertEqual(self.app(beta, 'Receive'), ([(ALPHA, 'info', '16', '')],))

    def test_revoke_disconnect_and_re_register(self):
        alpha, beta = self.client(), self.client()
        self.register(alpha, ALPHA)
        self.register(beta, BETA)
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(self.app, alpha, 'Call', '(sss)', (BETA, 'context.get', '{}'))
            request = h.wait_for(lambda: self.app(beta, 'Receive')[0])[0][3]
            self.app(beta, 'SendInfo', '(sss)', (ALPHA, 'queued', 'null'))
            self.cli('authorize', beta.get_unique_name(), '--revoke')
            self.assert_error('Disconnected', pending.result, 2)
            self.assertEqual(self.app(alpha, 'Receive'), ([],))
            self.assert_error('NotAuthorized', self.app, beta, 'Receive')
            self.assert_error('Disconnected', self.app, alpha, 'SendInfo', '(sss)', (BETA, 'queued', 'null'))

            self.register(beta, BETA)
            self.assertEqual(self.app(beta, 'Receive'), ([],))
            self.assert_error('InvalidArgument', self.app, beta, 'Reply', '(sbs)', (request, True, '{}'))
            self.app(alpha, 'SendInfo', '(sss)', (BETA, 'queued', 'null'))
            pending = worker.submit(self.app, beta, 'Call', '(sss)', (ALPHA, 'context.get', '{}'))
            h.wait_for(lambda: self.app(alpha, 'Receive')[0])
            alpha.close_sync(None)
            self.assert_error('Disconnected', pending.result, 2)
            self.assertEqual(self.app(beta, 'Receive'), ([],))

        replacement = self.client()
        self.register(replacement, ALPHA)
        self.assertEqual(self.app(replacement, 'Receive'), ([],))
        self.request(beta, BETA)
        self.assertEqual(self.app(beta, 'ListApps'), ([ALPHA, BETA],))
        self.request(beta, BETA, ('read',))
        self.assertEqual(self.app(replacement, 'ListApps'), ([ALPHA],))
        self.assert_error('NotAuthorized', self.app, beta, 'Register')
        self.app(replacement, 'Unregister')
        self.assert_error('NotAuthorized', self.app, replacement, 'ListApps')
        self.app(replacement, 'Register')
        self.assertEqual(self.app(replacement, 'ListApps'), ([ALPHA],))

    def test_timeout_removes_undelivered_command(self):
        alpha, beta = self.client(), self.client()
        self.register(alpha, ALPHA)
        self.register(beta, BETA)
        self.assert_error('TimedOut', self.app, alpha, 'Call', '(sss)', (BETA, 'slow', 'null'))
        self.assertEqual(self.app(beta, 'Receive'), ([],))


if __name__ == '__main__':
    unittest.main(verbosity=2)
