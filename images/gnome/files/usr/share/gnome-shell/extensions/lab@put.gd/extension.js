import Clutter from 'gi://Clutter';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

export default class {
    enable() {
        // With no mouse plugged in, GNOME can drop the pointer from the window under it a moment after it moved,
        // as if it had left. This keeps the pointer where it is, as a plugged-in mouse does.
        this._seat = (global.stage.context?.get_backend() ?? Clutter.get_default_backend()).get_default_seat();
        this._seat.inhibit_unfocus();
        // GNOME opens the overview after login and waits there for someone to leave it.
        if (!Main.layoutManager._startingUp)
            return;
        const had = Main.sessionMode.hasOverview;
        Main.sessionMode.hasOverview = false;
        Main.layoutManager.connectObject('startup-complete', () => (Main.sessionMode.hasOverview = had), this);
    }

    disable() {
        this._seat.uninhibit_unfocus();
        Main.layoutManager.disconnectObject(this);
    }
}
