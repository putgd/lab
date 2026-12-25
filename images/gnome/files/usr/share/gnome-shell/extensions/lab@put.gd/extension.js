import * as Main from 'resource:///org/gnome/shell/ui/main.js';

// GNOME opens the overview after login and waits there for someone to leave it.
export default class {
    enable() {
        if (!Main.layoutManager._startingUp)
            return;
        const had = Main.sessionMode.hasOverview;
        Main.sessionMode.hasOverview = false;
        Main.layoutManager.connectObject('startup-complete', () => (Main.sessionMode.hasOverview = had), this);
    }

    disable() {
        Main.layoutManager.disconnectObject(this);
    }
}
