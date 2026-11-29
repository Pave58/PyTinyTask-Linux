import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const BUS_NAME = 'org.pytinytask.GnomeBridge';
const OBJECT_PATH = '/org/pytinytask/GnomeBridge';

const IFACE_XML = `
<node>
  <interface name="org.pytinytask.GnomeBridge">
    <method name="GetCursorPos">
      <arg type="i" direction="out" name="x"/>
      <arg type="i" direction="out" name="y"/>
    </method>
    <method name="CaptureScreen">
      <arg type="b" direction="in" name="include_cursor"/>
      <arg type="b" direction="out" name="success"/>
      <arg type="s" direction="out" name="png_path"/>
    </method>
    <method name="StartCursorFeed">
      <arg type="u" direction="in" name="interval_ms"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
    <method name="StopCursorFeed">
      <arg type="b" direction="out" name="ok"/>
    </method>
    <method name="GetScreens">
      <arg type="s" direction="out" name="screens_json"/>
    </method>
    <method name="GetWindows">
      <arg type="s" direction="out" name="windows_json"/>
    </method>
    <method name="ActivateWindow">
      <arg type="s" direction="in" name="window_id"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
    <method name="MaximizeWindow">
      <arg type="s" direction="in" name="window_id"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
    <signal name="CursorPos">
      <arg type="i" name="x"/>
      <arg type="i" name="y"/>
    </signal>
  </interface>
</node>
`;

export default class PyTinyTaskBridgeExtension extends Extension {
    enable() {
        this._feedSourceId = 0;
        this._lastX = null;
        this._lastY = null;
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, this);
        this._dbus.export(Gio.DBus.session, OBJECT_PATH);
        this._ownerId = Gio.bus_own_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            null,
            null,
            null
        );
    }

    disable() {
        this._stopFeed();
        if (this._dbus) {
            this._dbus.unexport();
            this._dbus = null;
        }
        if (this._ownerId) {
            Gio.bus_unown_name(this._ownerId);
            this._ownerId = 0;
        }
    }

    _stopFeed() {
        if (this._feedSourceId) {
            GLib.source_remove(this._feedSourceId);
            this._feedSourceId = 0;
        }
        this._lastX = null;
        this._lastY = null;
    }

    _emitCursorIfChanged(force = false) {
        if (!this._dbus)
            return GLib.SOURCE_REMOVE;
        const [x, y] = global.get_pointer();
        const rx = Math.round(x);
        const ry = Math.round(y);
        if (force || rx !== this._lastX || ry !== this._lastY) {
            this._lastX = rx;
            this._lastY = ry;
            this._dbus.emit_signal('CursorPos', new GLib.Variant('(ii)', [rx, ry]));
        }
        return GLib.SOURCE_CONTINUE;
    }

    GetCursorPos() {
        const [x, y] = global.get_pointer();
        return [Math.round(x), Math.round(y)];
    }

    StartCursorFeed(intervalMs) {
        this._stopFeed();
        const clamped = Math.max(4, Math.min(200, Number(intervalMs) || 8));
        this._emitCursorIfChanged(true);
        this._feedSourceId = GLib.timeout_add(
            GLib.PRIORITY_DEFAULT,
            clamped,
            () => this._emitCursorIfChanged(false)
        );
        return true;
    }

    StopCursorFeed() {
        this._stopFeed();
        return true;
    }

    /**
     * Capture the whole stage to a PNG file from inside the Shell process.
     *
     * ``org.gnome.Shell.Screenshot`` over D-Bus (gnome-screenshot and any
     * other non-allowlisted caller) either flashes the screen or is denied by
     * the Shell's caller allowlist. Going through the Shell's own screenshot
     * object from an extension bypasses the allowlist and never creates a
     * Flashspot or plays the shutter sound: those belong to the D-Bus caller,
     * not to the capture.
     *
     * The PNG is written to a file and only the path crosses D-Bus: a 4K
     * frame can exceed dbus-daemon's per-message size limits, so no pixel
     * data travels through the bus.
     */
    async CaptureScreenAsync(params, invocation) {
        const [includeCursor] = params;
        let stream = null;
        let file = null;
        let success = false;
        try {
            const shooter = new Shell.Screenshot();
            // [content, scale, cursorContent, cursorPoint, cursorScale]
            const [content, scale, cursor, point, cursorScale] =
                await shooter.screenshot_stage_to_content();
            if (!content) {
                invocation.return_value(new GLib.Variant('(bs)', [false, '']));
                return;
            }
            const texture = content.get_texture();
            const useCursor = Boolean(includeCursor) && cursor !== null;
            file = Gio.File.new_for_path(
                `${GLib.get_user_runtime_dir()}/pytinytask-${GLib.uuid_string_random()}.png`);
            stream = file.create(Gio.FileCreateFlags.NONE, null);
            await Shell.Screenshot.composite_to_stream(
                texture, 0, 0, -1, -1, 1,
                useCursor ? cursor.get_texture() : null,
                useCursor ? Math.round(point.x) : 0,
                useCursor ? Math.round(point.y) : 0,
                useCursor ? cursorScale : 1,
                stream);
            await new Promise((resolve, reject) => {
                stream.close_async(GLib.PRIORITY_DEFAULT, null, (s, res) => {
                    try {
                        s.close_finish(res);
                        resolve();
                    } catch (e) {
                        reject(e);
                    }
                });
            });
            stream = null; // closed successfully; keep the file
            success = true;
            invocation.return_value(new GLib.Variant('(bs)', [true, file.get_path()]));
        } catch (e) {
            logError(e, 'PyTinyTask bridge: CaptureScreen failed');
            invocation.return_value(new GLib.Variant('(bs)', [false, '']));
        } finally {
            // Only a failure leaves a partial file behind; on success the
            // reader (the Python side) deletes the file after consuming it.
            // Nothing here may throw, or it would replace the return value.
            try {
                if (stream)
                    stream.close(null);
            } catch (e) {
                logError(e, 'PyTinyTask bridge: closing the capture stream failed');
            }
            if (!success && file) {
                try {
                    file.delete(null);
                } catch (e) {
                    // The file was never created (e.g. create() was denied).
                }
            }
        }
    }

    GetScreens() {
        const monitors = Main.layoutManager.monitors || [];
        const out = monitors.map((m, idx) => {
            let scale = Number(m.geometry_scale || 0);
            if (!scale && global.display && typeof global.display.get_monitor_scale === 'function')
                scale = Number(global.display.get_monitor_scale(m.index ?? idx) || 1);
            return {
                name: String(m.index ?? idx),
                x: Math.round(m.x),
                y: Math.round(m.y),
                w: Math.round(m.width),
                h: Math.round(m.height),
                scale: scale || 1,
            };
        });
        return JSON.stringify(out);
    }

    _findWindow(windowId) {
        const target = String(windowId);
        for (const actor of global.get_window_actors()) {
            const win = actor.get_meta_window();
            if (win && String(win.get_id()) === target)
                return win;
        }
        return null;
    }

    GetWindows() {
        const out = [];
        for (const actor of global.get_window_actors()) {
            const win = actor.get_meta_window();
            if (!win || win.minimized)
                continue;
            if (win.get_window_type() !== Meta.WindowType.NORMAL)
                continue;
            const frame = win.get_frame_rect();
            const client = typeof win.get_buffer_rect === 'function' ? win.get_buffer_rect() : frame;
            const area = typeof win.get_work_area_current_monitor === 'function'
                ? win.get_work_area_current_monitor()
                : frame;
            out.push({
                id: String(win.get_id()),
                pid: Number(win.get_pid() || 0),
                title: String(win.get_title() || ''),
                cls: String(win.get_wm_class() || ''),
                x: Math.round(frame.x),
                y: Math.round(frame.y),
                w: Math.round(frame.width),
                h: Math.round(frame.height),
                client_x: Math.round(client.x),
                client_y: Math.round(client.y),
                client_w: Math.round(client.width),
                client_h: Math.round(client.height),
                area_x: Math.round(area.x),
                area_y: Math.round(area.y),
                area_w: Math.round(area.width),
                area_h: Math.round(area.height),
                full_screen: Boolean(win.is_fullscreen()),
                active: Boolean(win.has_focus()),
            });
        }
        return JSON.stringify(out);
    }

    ActivateWindow(windowId) {
        const win = this._findWindow(windowId);
        if (!win)
            return false;
        Main.activateWindow(win);
        return true;
    }

    MaximizeWindow(windowId) {
        const win = this._findWindow(windowId);
        if (!win)
            return false;
        Main.activateWindow(win);
        win.maximize(Meta.MaximizeFlags.BOTH);
        return true;
    }
}
