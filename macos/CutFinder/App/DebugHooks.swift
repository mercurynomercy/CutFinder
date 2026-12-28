#if DEBUG
import AppKit

/// Debug-only automation: write commands (one per line) to
/// `~/Library/Application Support/CutFinder/debug-cmd.txt`; the app polls,
/// runs, and deletes the file. The app renders its own window for `snapshot`,
/// so no Screen Recording permission is needed.
///   snapshot:/path.png | snapshot-settings:/path.png | tab:1..7 | select:<clipID> | deselect
///   search:<text> | roll:a|b|photo|all | settings | cutsettings
///   winsize:<w>x<h> (main window content size, e.g. 1440x900) | cutsession:<id>
///   cuttrace:<turn> | cutphase:<turn>/<phase id> | cutnotes:on|off | cutsessions:on|off
///   subvideo:<path> | subout:<dir> | subexport
///   covervideo:<path> | covertitle:<main> | coversubtitle:<sub> | covercount:<n> | covergen | coverexport:<dir>
///   cuteffect:<n> (open the nth effect of the shot list) | cuteffectdelete:<n> | snapshot-popover:/path.png
///   effectplay:<id> | effectpreview:<id>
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
        case "winsize": resize(arg)
        case "cutsession": if let id = Int(arg) { Task { await app.cut.open(id, app.api) } }
        case "cuttrace": if let t = Int(arg) { app.cut.openTraces.insert(t) }
        case "cutphase": app.cut.phaseToggles[arg] = true
        case "cutnotes": app.cut.showNotes = arg == "on"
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
        case "cuteffect":
            if let n = Int(arg), app.cut.effects.indices.contains(n - 1) { app.cut.openEffect = app.cut.effects[n - 1].key }
        case "cuteffectdelete":
            if let n = Int(arg), app.cut.effects.indices.contains(n - 1) {
                let key = app.cut.effects[n - 1].key
                Task { try? await app.cut.deleteEffect(key, app.api) }
            }
        case "snapshot-popover":
            if let w = NSApp.windows.first(where: { $0.isVisible && $0.className.contains("Popover") }) { write(w, to: arg) }
        case "effectplay": app.effects.playing = arg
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

    private static func snapshot(_ path: String, settings: Bool) {
        let windows = NSApp.windows.filter { $0.isVisible && $0.contentView != nil }
        let target: NSWindow? = settings
            ? windows.first { $0.frame.width < 900 && $0.frame.height > 300 }
            : windows.first { $0.frame.width > 900 }
        if let target { write(target, to: path) }
    }

    private static func write(_ w: NSWindow, to path: String) {
        guard let view = w.contentView?.superview ?? w.contentView,
              let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
    }
}
#endif
