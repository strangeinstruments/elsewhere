import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Elsewhere panel: named experimental environments over selected config
// directories. The `elsewhere` CLI is the sole backend — every action here
// is one CLI invocation via Process argv arrays (no shell interpolation,
// no duplicated logic). CLI output is untrusted-shaped text: it is only
// ever shown with textFormat: PlainText, bounded in size.
Panel {
  id: root
  moduleName: "strangeinstruments.elsewhere"
  ipcTarget: "strangeinstruments.elsewhere"
  manageIpc: false

  property var anchorItem: null
  property var hostWidget: null
  readonly property var barIdentity: hostWidget || root

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  readonly property color contentForeground: bar ? bar.foreground : Commons.Color.foreground
  readonly property string contentFontFamily: bar ? bar.fontFamily : Style.font.family
  readonly property string homeDir: Quickshell.env("HOME") || ""

  // ---- State -------------------------------------------------------------
  property var envs: []
  property int selectedIndex: 0
  property var changes: []          // [{kind, rel, checked}]
  property bool busy: false
  property string pendingAction: ""
  property string pendingStatEnv: ""
  property string outputText: ""
  property string outputTitle: ""
  property string confirmMode: ""   // "", "apply", "discard"
  property string outBuffer: ""
  property string errBuffer: ""

  readonly property var selectedEnv: envs.length > 0
    ? envs[Math.min(Math.max(selectedIndex, 0), envs.length - 1)] : null
  readonly property string selectedName: selectedEnv ? selectedEnv.name : ""

  function open() {
    refreshList()
    root.controller.show()
  }

  function close() {
    confirmMode = ""
    root.controller.hide()
  }

  function toggle() {
    if (root.opened) root.close()
    else root.open()
  }

  function switchPanel(direction) {
    if (root.bar && typeof root.bar.switchPanelFrom === "function")
      return root.bar.switchPanelFrom(root.barIdentity, direction)
    return false
  }

  function bounded(text) {
    var s = String(text || "")
    return s.length > 20000 ? s.substring(0, 20000) + "\n…" : s
  }

  function validName(name) {
    return /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)
  }

  function expandHome(p) {
    if (p === "~") return homeDir
    if (p.indexOf("~/") === 0) return homeDir + p.substring(1)
    return p
  }

  // ---- CLI plumbing --------------------------------------------------------
  function runCli(action, argv) {
    if (cliProc.running) return false
    pendingAction = action
    busy = true
    outBuffer = ""
    errBuffer = ""
    cliProc.command = argv
    cliProc.running = true
    return true
  }

  function showOutput(title, text) {
    outputText = bounded(text)
    outputTitle = title
  }

  function refreshList() {
    runCli("list", ["elsewhere", "list"])
  }

  function refreshChanges() {
    if (!selectedName) { changes = []; return }
    // Tag ONLY on successful launch: tagging before a busy-dropped call
    // would let the in-flight stat for env A install under env B.
    if (runCli("stat", ["elsewhere", "diff", selectedName, "--stat"]))
      pendingStatEnv = selectedName
  }

  function selectEnv(index) {
    if (index < 0 || index >= envs.length) return
    selectedIndex = index
    confirmMode = ""
    changes = []
    refreshChanges()
  }

  function onCliExited(code) {
    busy = false
    var action = pendingAction
    pendingAction = ""
    var combined = (outBuffer + errBuffer).trim()
    if (action === "list") {
      var parsed = []
      var lines = combined.split("\n")
      for (var i = 0; i < lines.length; i++) {
        var line = lines[i].trim()
        if (!line || line.indexOf("#") === 0) continue
        var name = line.split(/\s+/)[0]
        if (name) parsed.push({ "name": name, "detail": line })
      }
      envs = parsed
      if (selectedIndex >= parsed.length) selectedIndex = Math.max(0, parsed.length - 1)
      // Never carry one environment's change list onto another: clear
      // unconditionally, then reload for the now-selected environment.
      changes = []
      confirmMode = ""
      if (parsed.length > 0) refreshChanges()
      return
    }
    if (action === "stat") {
      // A stat launched for env A must never install under env B if the
      // selection moved while it ran: discard and re-request for B.
      if (pendingStatEnv !== selectedName) { refreshChanges(); return }
      var list = []
      var slines = combined.split("\n")
      for (var j = 0; j < slines.length; j++) {
        var sline = slines[j].trim()
        if (!sline || sline.indexOf("#") === 0) continue
        var m = sline.match(/^(\S+)\s+(.+)$/)
        if (m) list.push({ "kind": m[1], "rel": m[2].trim(), "checked": true })
      }
      changes = list
      return
    }
    if (action === "fork" || action === "apply" || action === "discard" || action === "restore") {
      showOutput(action, combined || (code === 0 ? "ok" : "failed"))
      confirmMode = ""
      refreshList()
      return
    }
    // validate / diff / anything else: show combined output verbatim.
    showOutput(action + " (rc=" + code + ")", combined)
  }

  Process {
    id: cliProc
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.outBuffer = String(text || "")
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.errBuffer = String(text || "")
    }
    onExited: function(exitCode) { root.onCliExited(exitCode) }
  }

  // ---- Actions -------------------------------------------------------------
  function doFork() {
    var name = nameField.text.trim()
    var rawPaths = pathsField.text.trim().split(/\s+/).filter(function(p) { return p.length > 0 })
    if (!validName(name)) {
      showOutput("fork", "invalid environment name")
      return
    }
    if (rawPaths.length === 0) {
      showOutput("fork", "no directories given")
      return
    }
    var argv = ["elsewhere", "fork", name]
    for (var i = 0; i < rawPaths.length; i++) argv.push(expandHome(rawPaths[i]))
    runCli("fork", argv)
  }

  function doValidate() {
    if (!selectedName) return
    runCli("validate", ["elsewhere", "validate", selectedName])
  }

  function doDiff() {
    if (!selectedName) return
    runCli("diff", ["elsewhere", "diff", selectedName])
  }

  function checkedRels() {
    var rels = []
    for (var i = 0; i < changes.length; i++)
      if (changes[i].checked) rels.push(changes[i].rel)
    return rels
  }

  function doApply() {
    if (!selectedName) return
    if (confirmMode !== "apply") { confirmMode = "apply"; return }
    var argv = ["elsewhere", "apply", selectedName]
    var rels = checkedRels()
    if (rels.length > 0 && rels.length < changes.length) {
      for (var i = 0; i < rels.length; i++) argv.push("--only", rels[i])
    }
    confirmMode = ""
    runCli("apply", argv)
  }

  function doDiscard() {
    if (!selectedName) return
    if (confirmMode !== "discard") { confirmMode = "discard"; return }
    confirmMode = ""
    runCli("discard", ["elsewhere", "discard", selectedName])
  }

  function launchTerminal(argsText) {
    if (!validName(selectedName)) return
    if (root.bar) root.bar.run("omarchy-launch-terminal -e " + argsText)
  }

  function doShell() {
    launchTerminal("elsewhere run " + selectedName)
  }

  function doPreview() {
    launchTerminal("elsewhere run " + selectedName + " --share-display -- niri")
  }

  function moveCursor(dy) {
    if (envs.length === 0) return
    var next = Math.min(envs.length - 1, Math.max(0, selectedIndex + dy))
    if (next !== selectedIndex) selectEnv(next)
  }

  // ---- Layout ----------------------------------------------------------------
  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened
    centerOnBar: false
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(560))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      implicitHeight: column.implicitHeight
      blocked: nameField.activeFocus || pathsField.activeFocus
      onMoveRequested: function(dx, dy) { root.moveCursor(dy) }
      onActivateRequested: root.doValidate()
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Flickable {
        id: scroll
        anchors.fill: parent
        contentWidth: width
        contentHeight: column.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height

        Column {
          id: column
          width: scroll.width
          spacing: Style.space(10)

          Text {
            textFormat: Text.PlainText
            text: strings.t("title")
            color: root.contentForeground
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.subtitle
            font.bold: true
          }

          Text {
            textFormat: Text.PlainText
            text: strings.t("subtitle")
            color: Qt.darker(root.contentForeground, 1.4)
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WordWrap
            width: parent.width
          }

          // Environment list
          Text {
            textFormat: Text.PlainText
            text: strings.t("environments")
            color: Qt.darker(root.contentForeground, 1.4)
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.bodySmall
            font.letterSpacing: 1
          }

          Text {
            visible: root.envs.length === 0
            textFormat: Text.PlainText
            text: strings.t("empty")
            color: Qt.darker(root.contentForeground, 1.6)
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.body
            wrapMode: Text.WordWrap
            width: parent.width
          }

          Column {
            width: parent.width
            spacing: Style.space(2)

            Repeater {
              model: root.envs

              Rectangle {
                required property var modelData
                required property int index
                width: parent.width
                height: Style.space(26)
                radius: Style.cornerRadius
                color: index === root.selectedIndex
                  ? Qt.rgba(root.contentForeground.r, root.contentForeground.g, root.contentForeground.b, 0.12)
                  : "transparent"

                Text {
                  anchors.verticalCenter: parent.verticalCenter
                  x: Style.space(8)
                  textFormat: Text.PlainText
                  text: modelData.name
                  color: root.contentForeground
                  font.family: root.contentFontFamily
                  font.pixelSize: Style.font.body
                  font.bold: index === root.selectedIndex
                }

                MouseArea {
                  anchors.fill: parent
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.selectEnv(index)
                }
              }
            }
          }

          // Fork section
          Row {
            width: parent.width
            spacing: Style.space(8)

            TextField {
              id: nameField
              width: parent.width * 0.35
              placeholderText: strings.t("namePlaceholder")
              foreground: root.contentForeground
              font.family: root.contentFontFamily
            }

            TextField {
              id: pathsField
              width: parent.width * 0.63
              text: root.homeDir + "/.config/niri"
              placeholderText: strings.t("pathsPlaceholder")
              foreground: root.contentForeground
              font.family: root.contentFontFamily
            }
          }

          Button {
            text: strings.t("create")
            foreground: root.contentForeground
            fontFamily: root.contentFontFamily
            enabled: !root.busy
            onClicked: root.doFork()
          }

          // Actions on the selected environment
          Row {
            visible: root.selectedName !== ""
            spacing: Style.space(8)

            Button {
              text: strings.t("validate")
              foreground: root.contentForeground
              fontFamily: root.contentFontFamily
              enabled: !root.busy
              onClicked: root.doValidate()
            }
            Button {
              text: strings.t("diff")
              foreground: root.contentForeground
              fontFamily: root.contentFontFamily
              enabled: !root.busy
              onClicked: root.doDiff()
            }
            Button {
              text: strings.t("shell")
              foreground: root.contentForeground
              fontFamily: root.contentFontFamily
              onClicked: root.doShell()
            }
            Button {
              text: strings.t("preview")
              foreground: root.contentForeground
              fontFamily: root.contentFontFamily
              onClicked: root.doPreview()
            }
          }

          // Pending changes with per-file selection
          Text {
            visible: root.selectedName !== ""
            textFormat: Text.PlainText
            text: strings.t("changes")
            color: Qt.darker(root.contentForeground, 1.4)
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.bodySmall
            font.letterSpacing: 1
          }

          Text {
            visible: root.selectedName !== "" && root.changes.length === 0
            textFormat: Text.PlainText
            text: strings.t("noChanges")
            color: Qt.darker(root.contentForeground, 1.6)
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.body
          }

          Column {
            visible: root.changes.length > 0
            width: parent.width
            spacing: Style.space(2)

            Repeater {
              model: root.changes

              Button {
                required property var modelData
                required property int index
                width: parent.width
                text: (modelData.checked ? "☑ " : "☐ ") + modelData.kind + "  " + modelData.rel
                leftAlign: true
                foreground: root.contentForeground
                fontFamily: root.contentFontFamily
                tooltipText: modelData.rel
                onClicked: {
                  var cs = root.changes.slice()
                  cs[index].checked = !cs[index].checked
                  root.changes = cs
                }
              }
            }
          }

          Row {
            visible: root.selectedName !== ""
            spacing: Style.space(8)

            Button {
              text: root.confirmMode === "apply" ? strings.t("confirmApply") : strings.t("apply")
              foreground: root.contentForeground
              fontFamily: root.contentFontFamily
              enabled: !root.busy && root.changes.length > 0
              onClicked: root.doApply()
            }
            Button {
              text: root.confirmMode === "discard" ? strings.t("confirmDiscard") : strings.t("discard")
              foreground: root.contentForeground
              fontFamily: root.contentFontFamily
              enabled: !root.busy
              onClicked: root.doDiscard()
            }
            Button {
              visible: root.confirmMode !== ""
              text: strings.t("cancel")
              foreground: root.contentForeground
              fontFamily: root.contentFontFamily
              onClicked: root.confirmMode = ""
            }
          }

          Text {
            textFormat: Text.PlainText
            text: root.busy ? strings.t("busy") : ""
            color: Qt.darker(root.contentForeground, 1.4)
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.bodySmall
          }

          // Output (validation results, diffs, errors/conflicts)
          Text {
            id: statusLabel
            visible: root.outputText !== ""
            textFormat: Text.PlainText
            text: root.outputTitle !== "" ? root.outputTitle : strings.t("output")
            color: Qt.darker(root.contentForeground, 1.4)
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.bodySmall
            font.letterSpacing: 1
          }

          Text {
            visible: root.outputText !== ""
            textFormat: Text.PlainText
            text: root.outputText
            color: root.contentForeground
            font.family: root.contentFontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.Wrap
            width: parent.width
          }
        }
      }
    }
  }
}
