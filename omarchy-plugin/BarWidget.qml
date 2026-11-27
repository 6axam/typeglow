import QtQuick
import Quickshell
import Quickshell.Io
import qs.Ui

BarWidget {
  id: root
  moduleName: "maks.typeglow"

  // resolve relative to this plugin, regardless of where the user installed it
  readonly property string control: decodeURIComponent(
      Qt.resolvedUrl("service/typeglow").toString().replace(/^file:\/\//, ""))
  property bool serviceRunning: false
  property bool backendRunning: false
  property bool statusKnown: false
  property bool actionFailed: false
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  function refresh() {
    if (!state.running && !change.running && !restore.running) state.running = true
  }

  function toggle() {
    if (change.running || !statusKnown) return
    actionFailed = false
    change.command = [control, serviceRunning ? "stop" : "start"]
    change.running = true
  }

  Component.onCompleted: restore.running = true
  Timer { interval: 2000; running: true; repeat: true; onTriggered: root.refresh() }

  IpcHandler {
    target: "maks.typeglow"
    function toggle(): void { root.toggle() }
  }

  // Restore the saved preference; the supervisor keeps an explicit "off" off.
  Process {
    id: restore
    command: [root.control, "restore"]
    stdout: SplitParser { onRead: data => {} }
    stderr: SplitParser { onRead: data => {} }
    onExited: function(exitCode) {
      if (exitCode !== 0) root.actionFailed = true
      Qt.callLater(root.refresh)
    }
  }

  Process {
    id: state
    command: [root.control, "status"]
    stdout: SplitParser {
      onRead: data => {
        try {
          const value = JSON.parse(data)
          if (typeof value.backendRunning === "boolean") {
            root.serviceRunning = true
            root.backendRunning = value.backendRunning
            root.statusKnown = true
          }
        } catch (_) {
          if (data.trim() === "Typeglow stopped") {
            root.serviceRunning = false
            root.backendRunning = false
            root.statusKnown = true
          }
        }
      }
    }
    stderr: SplitParser { onRead: data => {} }
    onExited: function(exitCode) {
      if (exitCode !== 0) {
        root.serviceRunning = false
        root.backendRunning = false
        root.statusKnown = true
      }
    }
  }

  Process {
    id: change
    stdout: SplitParser { onRead: data => {} }
    stderr: SplitParser { onRead: data => {} }
    onExited: function(exitCode) {
      root.actionFailed = exitCode !== 0
      Qt.callLater(root.refresh)
    }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.backendRunning ? "󰌵" : "󰌶"
    active: root.actionFailed || (root.serviceRunning && !root.backendRunning)
    tooltipText: !root.statusKnown ? "Typeglow: checking…"
      : root.actionFailed ? "Typeglow: failed · click to retry"
      : root.serviceRunning && !root.backendRunning ? "Typeglow: backend stopped · click to stop"
      : root.backendRunning ? "Typeglow is on · click to turn off"
      : "Typeglow is off · click to turn on"
    interactive: root.statusKnown && !change.running
    onPressed: function(button) { if (button === Qt.LeftButton) root.toggle() }
  }
}
