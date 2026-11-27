import QtQuick
import QtQuick.Effects
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root

    // Captured alpha silhouettes live only as short-lived, uncached image sources.
    // The application's text never crosses this interface.
    property var monitors: []
    property int duration: 900
    property color glowColor: "#fff0c9"
    property real intensity: 1.0
    property real radius: 7
    property real now: Date.now()

    // Keep delegates (and decoded masks) stable across updates. Replacing a JS
    // array used by Repeater recreated every still-visible glow on every key.
    ListModel { id: glowModel; dynamicRoles: true }

    function finite(n) { return typeof n === "number" && isFinite(n); }

    function monitorFor(name) {
        for (let m of monitors)
            if (m.name === name) return m;
        return null;
    }

    function clear() {
        glowModel.clear();
    }

    function updateGlows(incoming) {
        const wanted = {};
        for (let g of incoming) wanted[String(g.id)] = true;
        for (let i = glowModel.count - 1; i >= 0; --i) {
            if (!wanted[String(glowModel.get(i).uid)]) glowModel.remove(i);
        }
        const positions = {};
        for (let i = 0; i < glowModel.count; ++i)
            positions[String(glowModel.get(i).uid)] = i;
        for (let g of incoming) {
            const key = String(g.id);
            const data = { uid:g.id, gx:g.x, gy:g.y, gw:g.w, gh:g.h,
                           bornAt:g.born, maskData:g.mask };
            if (positions[key] === undefined) {
                positions[key] = glowModel.count;
                glowModel.append(data);
            } else {
                const index = positions[key];
                const current = glowModel.get(index);
                for (let role in data)
                    if (current[role] !== data[role]) glowModel.setProperty(index, role, data[role]);
            }
        }
    }

    function accept(line) {
        try {
            const state = JSON.parse(line);
            if (state.op !== "state" || !Array.isArray(state.glows)
                    || !Array.isArray(state.monitors)) {
                clear();
                return;
            }
            if (finite(state.duration)) duration = Math.max(100, Math.min(5000, state.duration));
            if (typeof state.color === "string" && /^#[0-9a-fA-F]{6}$/.test(state.color))
                glowColor = state.color;
            if (finite(state.intensity)) intensity = Math.max(0, Math.min(1, state.intensity));
            if (finite(state.radius)) radius = Math.max(1, Math.min(64, state.radius));
            monitors = state.monitors.filter(m => typeof m.name === "string"
                && finite(m.x) && finite(m.y) && finite(m.width) && finite(m.height)
                && m.width > 0 && m.height > 0);
            now = Date.now();
            const incoming = state.glows.filter(g => finite(g.id) && finite(g.x) && finite(g.y)
                && finite(g.w) && finite(g.h) && finite(g.born)
                && g.w > 0 && g.w <= 512 && g.h > 0 && g.h <= 512
                && typeof g.mask === "string" && g.mask.length <= 204800
                && /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(g.mask)
                && now >= g.born - 100 && now - g.born < duration).slice(-256);
            updateGlows(incoming);
        } catch (_) {
            // Do not put malformed input (or potentially private data) in logs.
            clear();
        }
    }

    Process {
        id: backend
        command: [Quickshell.shellDir + "/backend-launch"]
        running: true
        stdout: SplitParser { onRead: data => root.accept(data) }
        // Production backend diagnostics must also contain no entered text.
        stderr: SplitParser { onRead: data => console.warn("Typeglow backend: " + data) }
        onExited: {
            root.clear();
            console.warn("Typeglow backend stopped; effect disabled.");
        }
        onRunningChanged: { if (!running) root.clear(); }
    }

    Timer {
        interval: 16
        repeat: true
        running: glowModel.count > 0
        onTriggered: {
            root.now = Date.now();
            for (let i = glowModel.count - 1; i >= 0; --i)
                if (root.now - glowModel.get(i).bornAt >= root.duration) glowModel.remove(i);
        }
    }

    IpcHandler {
        target: "typeglow"
        function geometry(): string {
            // Test diagnostics contain no pixels, masks or text.
            const result = [];
            for (let i = 0; i < glowModel.count; ++i) {
                const g = glowModel.get(i);
                result.push({ id:g.uid,x:g.gx,y:g.gy,w:g.gw,h:g.gh,born:g.bornAt });
            }
            return JSON.stringify(result);
        }
        function status(): string {
            const now = Date.now();
            return JSON.stringify({
                backendRunning: backend.running,
                activeGlows: glowModel.count,
                duration: root.duration,
                outputs: Quickshell.screens.map(s => ({
                    name: s.name,
                    mapped: root.monitorFor(s.name) !== null,
                    layer: "overlay", inputRegion: "empty", keyboardFocus: "none"
                }))
            });
        }
    }

    Variants {
        model: Quickshell.screens
        delegate: PanelWindow {
            id: panel
            required property var modelData
            screen: modelData
            property var origin: root.monitorFor(modelData.name)
            color: "transparent"
            anchors { top: true; bottom: true; left: true; right: true }
            exclusionMode: ExclusionMode.Ignore
            focusable: false
            mask: Region {}
            WlrLayershell.layer: WlrLayer.Overlay
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
            WlrLayershell.namespace: "typeglow"

            Repeater {
                model: glowModel
                delegate: Item {
                    id: glyph
                    required property int uid
                    required property real gx
                    required property real gy
                    required property real gw
                    required property real gh
                    required property real bornAt
                    required property string maskData
                    readonly property real age: Math.max(0, root.now - bornAt) / root.duration
                    x: gx - (panel.origin ? panel.origin.x : 0)
                    y: gy - (panel.origin ? panel.origin.y : 0)
                    width: gw
                    height: gh
                    opacity: root.intensity * Math.pow(Math.max(0, 1 - age), 0.45)
                    visible: panel.origin !== null && age < 1
                        && x + width + root.radius >= 0 && y + height + root.radius >= 0
                        && x - root.radius <= panel.width && y - root.radius <= panel.height

                    Image {
                        id: silhouette
                        anchors.fill: parent
                        source: glyph.maskData
                        visible: false
                        cache: false
                        asynchronous: false
                        fillMode: Image.Stretch
                    }

                    // Keep the halo tight: wide, fully opaque passes accumulate
                    // into a bright block when adjacent characters are typed.
                    MultiEffect {
                        anchors.fill: silhouette
                        source: silhouette
                        autoPaddingEnabled: true
                        blurEnabled: true
                        blurMax: 8
                        blur: Math.min(1, root.radius / 8)
                        blurMultiplier: Math.max(0, root.radius / 8 - 1)
                        colorization: 1
                        colorizationColor: root.glowColor
                        opacity: 1
                    }
                    MultiEffect {
                        anchors.fill: silhouette
                        source: silhouette
                        autoPaddingEnabled: true
                        blurEnabled: true
                        blurMax: 4
                        blur: 0.75
                        colorization: 1
                        colorizationColor: root.glowColor
                        opacity: 1
                    }
                    MultiEffect {
                        anchors.fill: silhouette
                        source: silhouette
                        autoPaddingEnabled: true
                        blurEnabled: true
                        blurMax: 4
                        blur: 0.65
                        colorization: 1
                        colorizationColor: Qt.rgba(1,
                            0.86 + 0.14 * root.glowColor.g,
                            0.72 + 0.28 * root.glowColor.b, 1)
                        opacity: 1
                    }
                    MultiEffect {
                        anchors.fill: silhouette
                        source: silhouette
                        autoPaddingEnabled: true
                        blurEnabled: true
                        blurMax: 4
                        blur: 0.55
                        colorization: 1
                        colorizationColor: root.glowColor
                        opacity: 0.55
                    }
                    MultiEffect {
                        anchors.fill: silhouette
                        source: silhouette
                        autoPaddingEnabled: true
                        blurEnabled: true
                        blurMax: 4
                        blur: 0.5
                        colorization: 1
                        colorizationColor: root.glowColor
                        opacity: 0.7
                    }
                }
            }
        }
    }
}
