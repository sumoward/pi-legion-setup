import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Bar widget + expandable panel for the Pi Swarm Omarchy surface (v1).
// Read-only by design: the panel can open the dashboard/workspace and
// refresh, nothing else. Merge/approve/spend stay in the deep dashboard
// and human gates — this plugin runs unsandboxed inside omarchy-shell.
// FT tokens only (theme/financial-times.json carries the same palette).
// UNVERIFIED on the Dell until loaded in omarchy-shell there.
Panel {
    id: root
    readonly property color ftPaper: "#fff1e5"
    readonly property color ftCard: "#fff7ef"
    readonly property color ftInk: "#33302e"
    readonly property color ftMuted: "#66605c"
    readonly property color ftClaret: "#990f3d"
    readonly property color ftTeal: "#0d7680"
    readonly property color ftRule: "#ccc1b7"
    readonly property string ftSerif: "Georgia"
    moduleName: "io.github.sumoward.pi-swarm"
    ipcTarget: "io.github.sumoward.pi-swarm.panel"
    manageIpc: true

    property string fixedEdge: "center"
    property bool inTraySection: false
    property bool underFullscreen: false
    readonly property bool vertical: bar ? bar.vertical : false
    readonly property int barSize: bar ? bar.barSize : Style.bar.sizeHorizontal

    // Own singleton service via capability-scoped PluginBarApi; poll until
    // it resolves (lazy service loading, same pattern as Meeting HUD).
    property var service: null
    function resolveService() {
        if (root.service) return
        if (!bar || !bar.shell || typeof bar.shell.serviceFor !== "function") return
        var svc = bar.shell.serviceFor("io.github.sumoward.pi-swarm")
        if (svc) root.service = svc
    }
    Timer {
        interval: 250
        repeat: true
        running: !root.service
        onTriggered: root.resolveService()
    }

    readonly property bool showWhenIdle: !!setting("showWhenIdle", true)
    readonly property string state: service ? service.state : "unknown"
    readonly property string barLabel: {
        if (!service) return "Pi …"
        var text = "Pi " + service.label
        if (service.queueCount > 0) text += " · q" + service.queueCount
        if (service.blockedCount > 0) text += " · !" + service.blockedCount
        return text
    }
    readonly property bool shouldShow: showWhenIdle || state !== "idle" || opened
    readonly property color statusDotColor: {
        if (state === "blocked") return Commons.Color.urgent
        if (state === "running" || state === "pr_ready") return root.ftTeal
        if (state === "queued" || state === "unknown") return Commons.Color.warning
        return root.ftMuted
    }
    readonly property string tooltipSummary: {
        if (!service) return "Pi Swarm (service unavailable)"
        var lines = ["Pi Swarm: " + service.label,
                     "Queue " + service.queueCount + " · blocked "
                     + service.blockedCount + " · PR-ready " + service.prReadyCount]
        if (service.currentTitle) lines.push("Now: " + service.currentTitle)
        if (service.handoffSummary) lines.push("Handoff: " + service.handoffSummary)
        if (service.error) lines.push("Status API: " + service.error)
        lines.push("Read-only — click for panel")
        return lines.join("\n")
    }

    function pushSettings() {
        if (service && typeof service.applySettings === "function")
            service.applySettings(settings)
    }
    onSettingsChanged: pushSettings()
    onServiceChanged: pushSettings()
    Component.onCompleted: { resolveService(); pushSettings() }

    Connections {
        target: root.service
        function onPanelToggleRequested() { root.toggle() }
    }

    // Open-only actions, delegated to the CLI so hotkey/menu/CLI parity
    // holds: every surface runs the same verb implementation.
    Process { id: actionProcess }
    function runVerb(verb) {
        if (actionProcess.running || !service) return
        actionProcess.command = [service.program, verb,
                                 "--dashboard-url", service.dashboardUrl]
        actionProcess.running = true
    }

    visible: shouldShow
    implicitWidth: shouldShow ? (vertical ? barSize : Math.max(Style.space(28), pillRow.implicitWidth + Style.space(14))) : 0
    implicitHeight: shouldShow ? (vertical ? Math.max(Style.space(28), verticalColumn.implicitHeight + Style.space(10)) : barSize) : 0

    Rectangle {
        id: barPill
        anchors.centerIn: parent
        width: root.vertical ? Math.max(Style.space(22), root.barSize - Style.space(6)) : root.implicitWidth
        height: root.vertical ? root.implicitHeight : Math.max(Style.space(20), root.barSize - Style.space(6))
        radius: Math.min(Style.cornerRadius > 0 ? Style.cornerRadius : Style.space(6), Math.min(width, height) / 2)
        color: root.state === "blocked" ? root.ftCard : root.ftPaper
        border.width: 1
        border.color: root.state === "blocked" ? Commons.Color.urgent : root.ftRule

        RowLayout {
            id: pillRow
            visible: !root.vertical
            anchors.centerIn: parent
            spacing: Style.space(6)
            Rectangle {
                width: Style.space(7); height: Style.space(7)
                radius: width / 2; color: root.statusDotColor
            }
            Text {
                text: root.barLabel
                textFormat: Text.PlainText
                font.family: root.bar ? root.bar.fontFamily : Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.weight: root.state === "running" || root.state === "blocked"
                    ? Font.Medium : Font.Normal
                color: root.state === "blocked" ? root.ftClaret : root.ftInk
                renderType: Text.NativeRendering
            }
        }
        ColumnLayout {
            id: verticalColumn
            visible: root.vertical
            anchors.centerIn: parent
            spacing: Style.space(4)
            Rectangle {
                Layout.alignment: Qt.AlignHCenter
                width: Style.space(7); height: Style.space(7)
                radius: width / 2; color: root.statusDotColor
            }
            Text {
                Layout.alignment: Qt.AlignHCenter
                text: "Pi"
                textFormat: Text.PlainText
                font.family: root.bar ? root.bar.fontFamily : Style.font.family
                font.pixelSize: Style.font.bodySmall
                color: root.ftInk
                renderType: Text.NativeRendering
            }
        }
        MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            cursorShape: Qt.PointingHandCursor
            onEntered: {
                if (root.bar && typeof root.bar.showTooltip === "function")
                    root.bar.showTooltip(barPill, root.tooltipSummary)
            }
            onExited: {
                if (root.bar && typeof root.bar.hideTooltip === "function")
                    root.bar.hideTooltip(barPill)
            }
            onClicked: function(mouse) {
                if (root.bar && typeof root.bar.hideTooltip === "function")
                    root.bar.hideTooltip(barPill)
                // Left: panel. Right: dashboard (deep view). Nothing else.
                if (mouse.button === Qt.RightButton) root.runVerb("dashboard")
                else root.toggle()
            }
        }
    }

    KeyboardPanel {
        id: hudPanel
        anchorItem: barPill
        bar: root.bar
        owner: root
        open: root.opened
        popoutSwitching: root.popoutSwitching
        popoutSwitchClosing: root.popoutSwitchClosing
        contentWidth: Style.space(330)
        contentHeight: loadedContent ? Math.max(Style.space(160), loadedContent.implicitHeight) : Style.space(220)
        focusTarget: loadedContent
        onOpenChanged: { if (!open && root.opened) root.close() }

        content: PanelKeyCatcher {
            id: panelRoot
            width: hudPanel.contentWidth
            implicitHeight: panelColumn.implicitHeight
            onCloseRequested: root.close()
            onTextKey: function(keyText) {
                var k = String(keyText || "").toLowerCase()
                if (k === "d") root.runVerb("dashboard")
                else if (k === "w") root.runVerb("workspace")
                else if (k === "r" && root.service) root.service.refresh()
            }

            Rectangle { anchors.fill: parent; color: root.ftPaper; border.color: root.ftRule; border.width: 1; z: -1 }
            ColumnLayout {
                id: panelColumn
                width: parent.width
                spacing: Style.space(10)

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Style.space(8)
                    Rectangle {
                        width: Style.space(9); height: Style.space(9)
                        radius: width / 2; color: root.statusDotColor
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: Style.space(2)
                        Text {
                            Layout.fillWidth: true
                            text: "Pi Swarm — " + (root.service ? root.service.label : "unknown")
                            textFormat: Text.PlainText
                            elide: Text.ElideRight
                            font.family: root.ftSerif
                            font.pixelSize: Style.font.body
                            font.weight: Font.DemiBold
                            color: root.ftInk
                            renderType: Text.NativeRendering
                        }
                        Text {
                            Layout.fillWidth: true
                            text: root.service
                                ? "Queue " + root.service.queueCount
                                  + " · blocked " + root.service.blockedCount
                                  + " · PR-ready " + root.service.prReadyCount
                                : "Service unavailable"
                            textFormat: Text.PlainText
                            elide: Text.ElideRight
                            font.family: Style.font.family
                            font.pixelSize: Style.font.bodySmall
                            color: root.ftMuted
                            renderType: Text.NativeRendering
                        }
                    }
                }

                Rectangle { Layout.fillWidth: true; height: 1; color: root.ftRule }

                Text {
                    Layout.fillWidth: true
                    visible: root.service && root.service.currentTitle !== ""
                    text: "Now: " + (root.service ? root.service.currentTitle : "")
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Style.font.family
                    font.pixelSize: Style.font.bodySmall
                    color: root.ftInk
                    renderType: Text.NativeRendering
                }
                Text {
                    Layout.fillWidth: true
                    visible: root.service && root.service.handoffSummary !== ""
                    text: "Last handoff: " + (root.service ? root.service.handoffSummary : "")
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Style.font.family
                    font.pixelSize: Style.font.bodySmall
                    color: root.ftMuted
                    renderType: Text.NativeRendering
                }
                Text {
                    Layout.fillWidth: true
                    visible: root.service && root.service.error !== ""
                    text: "Status API: " + (root.service ? root.service.error : "")
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Style.font.family
                    font.pixelSize: Style.font.bodySmall
                    color: root.ftClaret
                    renderType: Text.NativeRendering
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Style.space(8)
                    Repeater {
                        model: [
                            { label: "Dashboard [d]", verb: "dashboard" },
                            { label: "Workspace [w]", verb: "workspace" }
                        ]
                        delegate: Rectangle {
                            required property var modelData
                            Layout.fillWidth: true
                            height: Style.space(28)
                            color: root.ftCard
                            border.color: root.ftRule
                            border.width: 1
                            radius: 2
                            Text {
                                anchors.centerIn: parent
                                text: modelData.label
                                textFormat: Text.PlainText
                                font.family: Style.font.family
                                font.pixelSize: Style.font.bodySmall
                                color: root.ftTeal
                                renderType: Text.NativeRendering
                            }
                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.runVerb(modelData.verb)
                            }
                        }
                    }
                }
                Text {
                    Layout.fillWidth: true
                    text: "Read-only glance. Merge, approve and spend stay in the dashboard and human gates."
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font.family: Style.font.family
                    font.pixelSize: Style.font.bodySmall
                    color: root.ftMuted
                    renderType: Text.NativeRendering
                }
            }
        }
    }
}
