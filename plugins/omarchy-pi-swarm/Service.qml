import QtQuick
import Quickshell
import Quickshell.Io

// Headless singleton service for the Pi Swarm Omarchy surface (v1, read-only).
// Runs `bin/omarchy-pi-swarm watch` once for the whole shell: it polls the
// read-only status API, emits one JSON line per poll/transition, and sends
// stacked, DND-respecting notifications itself. This service only holds the
// latest surface record for BarWidget peers. No verb here can dispatch,
// approve, merge, stop, or spend — the plugin is unsandboxed, so v1 has no
// write path at all. UNVERIFIED on the Dell until loaded in omarchy-shell.
Item {
    id: service
    visible: false

    // Host-injected plugin properties
    property string omarchyPath: ""
    property var shell: null
    property var manifest: null
    property var pluginRegistry: null

    readonly property string pluginId: manifest && manifest.id ? String(manifest.id) : "io.github.sumoward.pi-swarm"
    readonly property string pluginDir: {
        if (manifest && manifest.__sourceDir) return String(manifest.__sourceDir).replace(/\/$/, "")
        return Qt.resolvedUrl(".").toString().replace(/^file:\/\//, "").replace(/\/$/, "")
    }
    readonly property string program: pluginDir + "/bin/omarchy-pi-swarm"

    // User settings (pushed by BarWidget from shell.json overrides)
    property string statusUrl: "http://127.0.0.1:8791/api/status"
    property string dashboardUrl: "http://127.0.0.1:8791/"
    property int pollIntervalMs: 5000
    property bool notifications: true

    // Latest normalized surface record (see bin/omarchy-pi-swarm normalize)
    property var surface: null
    property string lastEvent: ""

    readonly property string state: surface ? String(surface.state || "unknown") : "unknown"
    readonly property string label: surface ? String(surface.label || "unknown") : "unknown"
    readonly property int queueCount: surface ? Number(surface.queueCount || 0) : 0
    readonly property int blockedCount: surface ? Number(surface.blockedCount || 0) : 0
    readonly property int prReadyCount: surface ? Number(surface.prReadyCount || 0) : 0
    readonly property string currentTitle: surface && surface.currentTask
        ? String(surface.currentTask.title || surface.currentTask.id || "") : ""
    readonly property string handoffSummary: surface && surface.lastHandoff
        ? String(surface.lastHandoff.summary || "") : ""
    readonly property string error: surface ? String(surface.error || "") : ""

    signal panelToggleRequested()

    function applySettings(cfg) {
        if (!cfg || typeof cfg !== "object") return
        var restart = false
        if (cfg.statusUrl !== undefined && String(cfg.statusUrl) !== statusUrl) {
            statusUrl = String(cfg.statusUrl); restart = true
        }
        if (cfg.dashboardUrl !== undefined) dashboardUrl = String(cfg.dashboardUrl)
        if (cfg.pollIntervalMs !== undefined && isFinite(Number(cfg.pollIntervalMs))) {
            var ms = Math.max(1000, Math.round(Number(cfg.pollIntervalMs)))
            if (ms !== pollIntervalMs) { pollIntervalMs = ms; restart = true }
        }
        if (cfg.notifications !== undefined && !!cfg.notifications !== notifications) {
            notifications = !!cfg.notifications; restart = true
        }
        if (restart && watchProcess.running) {
            watchProcess.running = false
            Qt.callLater(function() { watchProcess.running = true })
        }
    }

    // IPC surface for hotkeys/menu: omarchy-shell io.github.sumoward.pi-swarm togglePanel
    // Read-only verbs only; there is deliberately no merge/approve IPC.
    function togglePanel() { panelToggleRequested() }
    function refresh() {
        if (!watchProcess.running) watchProcess.running = true
    }

    Process {
        id: watchProcess
        command: {
            var argv = [service.program, "watch",
                        "--status-url", service.statusUrl,
                        "--dashboard-url", service.dashboardUrl,
                        "--interval", String(Math.max(1, service.pollIntervalMs / 1000))]
            if (!service.notifications) argv.push("--no-notify")
            return argv
        }
        running: true
        stdout: SplitParser {
            onRead: function(line) {
                try {
                    var record = JSON.parse(line)
                    if (record.type === "status") service.surface = record
                    else if (record.type === "event")
                        service.lastEvent = String(record.kind || "") + ": " + String(record.id || "")
                } catch (e) { /* a bad line must never stall the shell */ }
            }
        }
        onExited: function(exitCode) {
            // Status API down or CLI missing: surface stays last-known /
            // unknown and we retry slowly instead of spinning.
            restartTimer.start()
        }
    }

    Timer {
        id: restartTimer
        interval: 15000
        repeat: false
        onTriggered: watchProcess.running = true
    }
}
