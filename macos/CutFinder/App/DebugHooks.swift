#if DEBUG
import AppKit

/// Debug-only automation: write commands (one per line) to
/// `~/Library/Application Support/CutFinder/debug-cmd.txt`; the app polls,
/// runs, and deletes the file. The app renders its own window for `snapshot`,
/// so no Screen Recording permission is needed.
///   snapshot:/path.png | snapshot-settings:/path.png | tab:1..8 | select:<clipID> | deselect
///   search:<text> | roll:a|b|photo|all | settings | cutsettings | memory:on|off | snapshot-sheet:/path.png
///   winsize:<w>x<h> (main window content size, e.g. 1440x900) | cutsession:<id>
///   cutday:<yyyy-mm-dd> | cutadd:<clip name> | cutinsert
///   cuttrace:<turn> | cutphase:<turn>/<phase id> | cutsessions:on|off
///   subvideo:<path> | subout:<dir> | subexport
///   covervideo:<path> | covertitle:<main> | coversubtitle:<sub> | covercount:<n> | covergen | coverexport:<dir>
///   effectplay:<id> | effectpreview:<id>
///   soundadd:<path> | soundsplit:<path> | soundedit:<id>
enum DebugHooks {
    private static var installed = false

    static func install(_ app: AppState) {
        guard !installed else { return }
        installed = true
        let url = PayloadPaths.userDefault().supportDir.appendingPathComponent("debug-cmd.txt")
        Task { @MainActor in
            while true {
                try? await Task.sleep(for: .milliseconds(400))
                guard let s = try? String(contentsOf: url, encoding: .utf8) else { continue }
                try? FileManager.default.removeItem(at: url)
                for line in s.split(separator: "\n") {
                    handle(String(line), app)
                    try? await Task.sleep(for: .milliseconds(600))
                }
            }
        }
    }

    static func handle(_ cmd: String, _ app: AppState) {
        let parts = cmd.split(separator: ":", maxSplits: 1).map(String.init)
        let arg = parts.count > 1 ? parts[1] : ""
        switch parts.first {
        case "snapshot": snapshot(arg, settings: false)
        case "snapshot-settings": snapshot(arg, settings: true)
        case "tab": if let n = Int(arg), let t = NavTab(rawValue: n) { app.tab = t }
        case "select": app.selectedClipID = Int(arg)
        case "deselect": app.selectedClipID = nil
        case "search": app.searchText = arg
        case "roll": app.filter.roll = RollType(rawValue: arg)
        case "settings": app.settingsRequest += 1
        case "cutsettings": app.showCutSettings = true
        case "memory": app.showMemory = arg == "on"
        case "snapshot-sheet": snapshot(arg, sheet: true)
        case "winsize": resize(arg)
        case "cutsession": if let id = Int(arg) { Task { await app.cut.open(id, app.api) } }
        case "cuttrace": if let t = Int(arg) { app.cut.openTraces.insert(t) }
        case "cutday": app.cut.openDays.insert(arg)
        case "cutadd": if let c = app.cut.unused.flatMap(\.clips).first(where: { $0.name == arg }) {
            Task { await app.setAddedBack(c, !c.added) }
        }
        case "cutinsert": Task { await app.insertAdded() }
        case "cutphase": app.cut.phaseToggles[arg] = true
        case "cutsessions": app.cut.showSessions = arg == "on"
        case "subvideo": app.subtitles.videoPath = arg
        case "subout": app.subtitles.outDir = arg
        case "subexport": Task { await app.subtitles.export(app.api) }
        case "covervideo": app.covers.videoPath = arg
        case "covertitle": app.covers.title = arg
        case "coversubtitle": app.covers.subtitle = arg
        case "covercount": if let n = Int(arg) { app.covers.count = n }
        case "covergen": Task { await app.covers.generate(app.api) }
        case "coverexport": Task { await app.covers.export(app.api, to: arg, indexes: nil) }
        case "effectplay": app.effects.playing = arg
        case "soundadd": Task { await app.sounds.add([URL(fileURLWithPath: arg)], app.api) }
        case "soundsplit": Task { await app.sounds.split(URL(fileURLWithPath: arg), app.api) }
        case "soundedit": app.sounds.editing = app.sounds.sounds.first { $0.id == arg }
        case "effectpreview": Task { await app.effects.makePreview(arg, app.api) }
        default: break
        }
    }

    private static func resize(_ arg: String) {
        let wh = arg.split(separator: "x").compactMap { Double($0) }
        guard wh.count == 2, let w = NSApp.windows.first(where: { $0.isVisible && $0.frame.width > 900 }) else { return }
        w.setContentSize(NSSize(width: wh[0], height: wh[1]))
        w.center()
    }

    private static func snapshot(_ path: String, settings: Bool = false, sheet: Bool = false) {
        let windows = NSApp.windows.filter { $0.isVisible && $0.contentView != nil }
        let target: NSWindow? = sheet ? windows.first { $0.isSheet } : settings
            ? windows.first { $0.frame.width < 900 && $0.frame.height > 300 }
            : windows.first { $0.frame.width > 900 }
        guard let w = target, let view = w.contentView?.superview ?? w.contentView,
              let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
    }
}
#endif
