# Unity Phone bridge and messages

Unity Phone owns calling on Android and Linux. The main Unity interface contains no calls page, call controls or call popup. Unity Android 0.1.43 and unityd relay authenticated commands, complete snapshots and ordered events; Android Unity Phone 1.1.0 remains the only owner of Telecom and phone providers.

## Set up the Phone mirror

1. Install the matching Android Unity and Unity Phone APKs. Keep existing installations and signing identities intact; an old original-key Unity installation cannot be upgraded with the newer selected persistent key.
2. Make Unity Phone the default Android Phone app, allow the desired calling/contact/history permissions and enable its companion access.
3. Pair the phone in Unity. Run `unity-phone` on Linux and enable **Unity Phone bridge** in its Settings. Main Unity has no call feature controls.
4. Use Phone's Recents, Contacts, Favorites, Keypad and Settings. Its independent call window follows phone-originated incoming/outgoing/call-waiting events, including while the main Unity window is closed. Close the Phone window to keep it available in the background, or quit it explicitly.

The popup exposes answer/decline/end, mute, hold/resume, add/swap/merge/split, conference participants, available SIM choices, post-dial confirmation, DTMF and every Android audio endpoint. Android capabilities decide which actions are available. The primary answer/end controls stay outside the scrolling details. The local timer needs no transport polling.

Phone supports contacts/search/favorites, device-contact editing with typed fields and photos, groups/link/separate, vCard export, recents/missed filtering/deletion, shared speed dial and phone preferences. Android system permissions, emergency calls, lock-screen presentation and synchronized-account editors stay on the phone. Remote emergency calls and service codes are denied.

`call_control.phone_state` retains every primitive Phone field; `phone_event` preserves event identity/sequence/time/data. Full RPC uses `Device1.Execute` with feature `call_control`, action `phone` and `{method,args}`. Explicit methods and parameter limits are validated before transport and again by Phone. Getters/results and callbacks are generation-bound and private views clear on loss of connectivity or consent. For known devices, a change signal makes one asynchronous D-Bus read, without periodic polling. See the Phone source's `linux/latency-results.json` for loopback TLS + daemon + D-Bus measurements; physical device latency remains unmeasured.

## Optional computer audio and legacy clients

Choose **Audio** in the Phone popup for Android endpoints or optional computer audio with separate output/microphone selectors. Bluetooth hands-free support is required for computer audio; no Bluetooth setup is required for remote call controls themselves. Unity's existing sound-server router owns audio links and restores profiles on stop, disconnect or crash. Legacy HFP APIs remain for older clients, but create no daemon-owned call notifications or Unity call UI.

Run `./scripts/setup-bluetooth-calls.sh` only if computer audio needs configuration. It requests administrator authentication for oFono setup and briefly restarts WirePlumber. Stop computer audio first, then reconnect the phone and enable its Calls profile. Saved phone selections, independent microphone/output devices, feedback rejection, delayed endpoints, mute preservation, cancellation and crash restoration remain supported.

## SMS

Messages has a conversation sidebar, per-address replies, a multiline composer and older-message pagination. SMS permission and phone-side opt-in are checked for every operation. Select a default SMS SIM in Android settings before sending. Carrier charges may apply.

A send returns `message_id` and `submitted_to_modem`. Distinct sent and delivery PendingIntents identify each multipart segment. All segments must succeed before `sent` or `delivered` appears. Duplicate or out-of-order reports do not count a segment twice. Failures appear as `failed` or `delivery_failed`; a carrier that never sends a delivery receipt remains unconfirmed. Provider revision events refresh conversations without dropping cached delivery reports. Reports are bounded and session-only, and sending is never automatically replayed across disconnects.

This is SMS, without MMS attachments or RCS. SMS does not require the default SMS role. The default Phone role belongs only to Unity Phone. Android/OEM/installer/store policy can restrict SMS and call-log access. Unity does not delete phone messages or call history.

## Public API and protocol

`org.unityconnect.Telephony1` retains ListMessages, SendSms, ControlCall and GetSnapshot, and adds ListConversation(address,offset), Dial(number), ListContacts(query,offset), ListRecentCalls(offset), ControlCallById(action,call_id), SendTone(call_id,tone), SetMuted(bool), SetAudioRoute(route), ListAudioDevices, StartDesktopAudio(address), StopDesktopAudio and SelectDesktopAudioDevices(output,microphone). Query methods return owned operation paths like other Unity features. GetSnapshot retains legacy state/number fields and adds call_notifications, call_control, call_audio and sms objects. Read/control grants are enforced before access.

`Device1.Execute` accepts `call_control` actions refresh, dial, answer, reject, hangup, hold, unhold, mute, dtmf, route, contacts, history, audio_devices, audio_start, audio_stop, audio_mute, audio_select, hfp_devices and hfp_select. List commands accept offset (0..100000) and limit (1..100), returning next_offset or null. The daemon handles audio_* and live HFP controls locally. `hfp_devices` lists oFono HFP phones; `hfp_select` takes their `address`, powers up that modem if needed and persists the selected phone. The companion publishes `backend:"bluetooth_hfp"`; its empty refresh snapshot cannot replace live HFP state. Old companions retain their existing call-control path. oFono call object paths receive fresh runtime UUIDs, are revalidated before each action, and are invalidated on call removal or service restart. Multi-call hold/resume is offered only when a single call can be switched independently; unsupported carrier/headset operations report the backend error. `audio_devices` returns `devices` (phone gateways), `outputs`, and `microphones`; local entries have `id`, `name`, and `bluetooth`. `audio_start` accepts `address` and optional `output`/`microphone`, with an empty or omitted local selection following the system default. `audio_select` requires both local selections and changes an existing route without transferring the phone call again. Bluetooth local IDs are `bluetooth:MAC_ADDRESS`; other local IDs are sound-server node names. Local route snapshots include `state` (`active`, `waiting`, or `stopped`), `muted`, `output`, `microphone`, resolved `output_name`/`microphone_name`, and an actionable `error`. `audio_stop` also reports `restoration_pending` when a disconnected card still needs cleanup. The existing `StartDesktopAudio(address)` method remains compatible and starts with system defaults. Calls, contacts and history contain bounded strings; live call IDs are 32 lowercase hexadecimal characters. A call event is `{calls:[{id,state,number,name,connect_time,can_hold,conference}],muted,route,routes}`. A message report event is `{message_id,state,revision}`; a provider change can be `{revision}`. Old companions continue to advertise call_control as unavailable.

Examples (replace DEVICE and CALL_ID):

```sh
unityctl run DEVICE call_control dial '{"number":"+15551234567"}'
unityctl run DEVICE call_control contacts '{"query":"Alex","offset":0}'
unityctl run DEVICE call_control history '{}'
unityctl run DEVICE call_control answer '{"call_id":"CALL_ID"}'
unityctl run DEVICE call_control audio_devices '{}'
unityctl run DEVICE call_control audio_select '{"output":"bluetooth:11:22:33:44:55:66","microphone":"alsa_input.example"}'
unityctl run DEVICE call_control dtmf '{"call_id":"CALL_ID","tone":"#"}'
unityctl run DEVICE sms list '{"address":"+15551234567","offset":80}'
```

## Validation

`tests/telephony_integration.py` covers actual TLS/D-Bus RPC/results, schema rejection, contacts, tones, SMS reports, and the existing isolated Bluetooth audio lifecycle. Rust tests cover bounded Phone methods. `tests/launcher.py` covers the PID-verified separate Phone launcher, automatic activation and daemon restart. `Unity_Phone/linux/tests/test_ui.py` exercises native libadwaita controls and private-data clearing; `test_bridge.py` tests the production asynchronous client against a real daemon/TLS peer and records local push latency. Physical cellular/carrier behavior and audio quality still require paired-device acceptance.

## Preserving manual audio choices

Unity Phone 1.1.1 / Unity 0.1.44 attach a monotonic selection version to explicit phone audio requests. The Linux Phone app starts computer audio only after the phone confirms the exact Bluetooth target and requested version. Later phone choices cancel pending setup. The daemon releases loopbacks when the phone changes its endpoint or Bluetooth target, and defers its owned profile restoration until call end. Background refresh preserves externally changed Bluetooth profiles; an explicit computer audio selection can request them again.

Normal phone media output is separate: **Unity → Media → Phone media output → Use output**. The `sound` feature queries Android system media routes through the existing Shizuku user service and performs one transfer per explicit action. Opening, refreshing or changing the picker alone makes no route request. Controls are unavailable during calls, without Shizuku authorization, or on unsupported Android versions. See Android's [MediaRouter2 API](https://developer.android.com/reference/android/media/MediaRouter2) for system-routing permissions and the `android` package proxy.
