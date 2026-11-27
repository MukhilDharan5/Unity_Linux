import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

export default class UnityContinuity extends Extension {
    enable() {
        this._shield = Main.screenShield;
        if (!this._shield)
            return;
        this._tracker = Shell.WindowTracker.get_default();
        this._focusSignal = global.display.connect('notify::focus-window', () => { this._rememberApp(); this._reportUsage(); });
        this._lockSignal = this._shield.connect('locked-changed', () => { this._lockChanged(); this._reportUsage(); });
        this._overviewShowing = Main.overview.connect('showing', () => this._reportUsage());
        this._overviewHidden = Main.overview.connect('hidden', () => this._reportUsage());
        this._rememberApp();
        this._usageTimer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 5, () => {
            this._reportUsage();
            return GLib.SOURCE_CONTINUE;
        });
        this._reportUsage();
    }

    _reportUsage(stopping = false) {
        const window = global.display.get_focus_window();
        const app = window ? this._tracker?.get_window_app(window) : null;
        const idle = Math.min(4294967295, Math.max(0, global.backend.get_core_idle_monitor().get_idletime()));
        const active = !stopping && !this._shield.locked && !this._shield.active &&
            Main.sessionMode.currentMode === 'user' && !Main.overview.visible && idle < 60000;
        Gio.DBus.session.call('org.unityconnect.WellBeing', '/org/unityconnect/WellBeing',
            'org.unityconnect.WellBeing1', 'Report',
            new GLib.Variant('(ssbu)', [app?.get_app_info()?.get_id() || '', app?.get_name() || '', active, idle]),
            null, Gio.DBusCallFlags.NONE, 3000, null, (bus, result) => {
                try { bus.call_finish(result); } catch { /* WellBeing is optional. */ }
            });
    }

    _rememberApp() {
        if (this._shield.locked || this._shield.active || Main.sessionMode.currentMode !== 'user')
            return;
        const window = global.display.get_focus_window();
        if (!window)
            return;
        const app = this._tracker.get_window_app(window);
        const id = app?.get_app_info()?.get_id();
        const name = app?.get_name();
        this._app = id && name && !id.startsWith('org.unityconnect.') ? [id, name] : null;
    }

    _lockChanged() {
        if (!this._shield.locked) {
            this._rememberApp();
            return;
        }
        if (!this._app)
            return;
        Gio.DBus.session.call('org.unityconnect', '/org/unityconnect/Manager',
            'org.unityconnect.Manager1', 'DesktopLocked', new GLib.Variant('(ss)', this._app),
            null, Gio.DBusCallFlags.NO_AUTO_START, 3000, null, (bus, result) => {
                try {
                    bus.call_finish(result);
                } catch {
                    // Unity can be stopped or a phone can disconnect during lock.
                }
            });
    }

    disable() {
        if (this._tracker && this._shield) this._reportUsage(true);
        if (this._usageTimer) GLib.Source.remove(this._usageTimer);
        this._usageTimer = 0;
        if (this._overviewShowing) Main.overview.disconnect(this._overviewShowing);
        if (this._overviewHidden) Main.overview.disconnect(this._overviewHidden);
        this._overviewShowing = this._overviewHidden = 0;
        if (this._focusSignal)
            global.display.disconnect(this._focusSignal);
        if (this._lockSignal)
            this._shield.disconnect(this._lockSignal);
        this._focusSignal = 0;
        this._lockSignal = 0;
        this._shield = null;
        this._tracker = null;
        this._app = null;
    }
}
