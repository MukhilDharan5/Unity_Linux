# Local Unity app messaging

Unity apps on the same Linux desktop can send JSON updates and call each other's commands through `unityd`. Use the session bus name `org.unityconnect`, object path `/org/unityconnect/Apps`, and interface `org.unityconnect.AppBus1`. Unity's device state and controls are available through `Manager1` and `Device1`. [Public D-Bus API](dbus-api.md)

## Connect an app

1. Open a session D-Bus connection and keep it open. Use this connection for access, registration, sending and receiving.
2. Call `Manager1.RequestAccess(app_id, ["apps"])` at `/org/unityconnect/Manager`. Choose a stable reverse-DNS ID such as `org.unityconnect.automate`. The returned value is the connection's unique D-Bus name.
3. The user reviews the request with `unityctl clients` and approves the specific connection with `unityctl authorize :1.N`. Check `Manager1.GetAccessStatus()` for approval.
4. Subscribe to `AppBus1.InboxChanged` from `org.unityconnect`, call `Register()`, and then call `Receive()` to drain any messages that already arrived. Drain again on each `InboxChanged` signal.

The `apps` scope authorizes local app messaging independently of `read` and `control`. The broker derives the sender's app ID from the approved connection. The client-supplied ID identifies the app within Unity, so the user should approve it only for the intended client. A receiving app defines its own topics, commands, payload schemas and sender rules.

Use `Unregister()` to go offline while keeping the connection open. `unityctl authorize :1.N --revoke` revokes that connection's grant. Unregistration, losing the `apps` grant or disconnecting releases the ID, clears queued messages involving the connection and ends its pending calls. Changing the app ID or expanding the requested scopes requires fresh approval and registration. When `unityd` restarts, repeat access and registration with the new daemon owner.

## AppBus1

[D-Bus introspection XML](api/appbus1.xml)

| Member | D-Bus inputs → outputs | Behavior |
| --- | --- | --- |
| `Register` | `()` → `()` | Go online with the approved app ID. Repeating this call on the same connection succeeds. One connection can register each ID at a time. |
| `Unregister` | `()` → `()` | Go offline. |
| `ListApps` | `()` → `as` | List registered app IDs, including the caller. |
| `SendInfo` | `sss` → `()` | Queue `target`, `topic`, `payload_json` as a one-way update. A successful return confirms queuing. |
| `Call` | `sss` → `bs` | Send `target`, `command`, `payload_json` and wait up to 10 seconds for `ok`, `payload_json` from the recipient. `ok=false` is an app-reported failure. |
| `Receive` | `()` → `a(ssss)` | Drain the caller's inbox in arrival order. Each item is `(sender_app, topic_or_command, payload_json, request_id)`. An empty `request_id` indicates a one-way update. |
| `Reply` | `sbs` → `()` | Complete a command with `request_id`, `ok`, `payload_json`. Only the recipient can reply, once. |
| `InboxChanged` signal | `()` | Wake the recipient when its inbox becomes nonempty. The signal carries no message data. |

The broker accepts up to 16 KiB of UTF-8 JSON per payload, 16 unread messages per app and 64 pending commands across the session. App IDs follow D-Bus well-known name syntax and are at most 128 bytes. Topics and command names contain 1–64 ASCII letters, digits, dots, underscores or hyphens.

Errors use the `org.unityconnect.Error.` prefix. `NotAuthorized` covers missing approval, registration or reply ownership. `InvalidArgument` covers invalid input or an unknown or expired reply ID. `Busy` means the ID is in use or a queue limit was reached. `Disconnected` means an endpoint is offline or went offline while a command was pending. `TimedOut` means the broker expired a command before receiving a reply. A command already read by its recipient can still have taken effect. The broker holds messages in memory and drains them once.

GUI apps should make D-Bus calls asynchronously, especially `Call`, so their inbox handler keeps running. Set the client timeout longer than 10 seconds for `Call` so the broker can return its own timeout error.

## Try two clients

Save this script as `app_demo.py` with Python and PyGObject installed. Run `python3 app_demo.py receiver` and `python3 app_demo.py sender` in separate terminals. For each client, run the printed `unityctl authorize` command in another terminal and then press Enter. Register the receiver before continuing the sender.

```python
import json
import sys
from gi.repository import Gio, GLib

BUS = 'org.unityconnect'
MANAGER = '/org/unityconnect/Manager'
APPS = '/org/unityconnect/Apps'
APP_BUS = 'org.unityconnect.AppBus1'
RECEIVER = 'org.unityconnect.demo.receiver'
SENDER = 'org.unityconnect.demo.sender'

role = sys.argv[1] if len(sys.argv) == 2 else ''
if role not in ('receiver', 'sender'):
    sys.exit('Usage: python3 app_demo.py receiver|sender')

bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

def call(path, interface, method, signature='()', args=()):
    return bus.call_sync(BUS, path, interface, method, GLib.Variant(signature, args),
                         None, Gio.DBusCallFlags.NONE, 15000, None).unpack()

def app(method, signature='()', args=()):
    return call(APPS, APP_BUS, method, signature, args)

def receive(*_):
    for sender, name, payload, request_id in app('Receive')[0]:
        if request_id:
            allowed = sender == SENDER and name == 'echo'
            reply = payload if allowed else json.dumps({'error': 'Unsupported command or sender'})
            app('Reply', '(sbs)', (request_id, allowed, reply))
        elif sender == SENDER and name == 'status':
            print(json.loads(payload), flush=True)

app_id = RECEIVER if role == 'receiver' else SENDER
client, = call(MANAGER, 'org.unityconnect.Manager1', 'RequestAccess',
               '(sas)', (app_id, ['apps']))
input(f'Run unityctl authorize {client}, then press Enter. ')
if role == 'receiver':
    bus.signal_subscribe(BUS, APP_BUS, 'InboxChanged', APPS, None,
                         Gio.DBusSignalFlags.NONE, receive)
app('Register')

if role == 'receiver':
    receive()
    print('Receiver ready', flush=True)
    GLib.MainLoop().run()
else:
    app('SendInfo', '(sss)', (RECEIVER, 'status', '{"ready":true}'))
    ok, result = app('Call', '(sss)', (RECEIVER, 'echo', '{"text":"Hello Unity"}'))
    print(ok, json.loads(result))
```
