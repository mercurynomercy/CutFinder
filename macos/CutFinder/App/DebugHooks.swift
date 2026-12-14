#if DEBUG
import AppKit

/// Debug-only automation: write commands (one per line) to
/// `~/Library/Application Support/CutFinder/debug-cmd.txt`; the app polls,
/// runs, and deletes the file. The app renders its own window for `snapshot`,
/// so no Screen Recording permission is needed.
///   snapshot:/path.png | snapshot-settings:/path.png | tab:1..6 | select:<clipID> | deselect
///   search:<text> | roll:a|b|photo|all | settings | cutsettings
///   subvideo:<path> | subout:<dir> | subexport
///   covervideo:<path> | covertitle:<main> | coversubtitle:<sub> | covercount:<n> | covergen | coverexport:<dir>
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
        case "subvideo": app.subtitles.videoPath = arg
        case "subout": app.subtitles.outDir = arg
        case "subexport": Task { await app.subtitles.export(app.api) }
        case "covervideo": app.covers.videoPath = arg
        case "covertitle": app.covers.title = arg
        case "coversubtitle": app.covers.subtitle = arg
        case "covercount": if let n = Int(arg) { app.covers.count = n }
        case "covergen": Task { await app.covers.generate(app.api) }
        case "coverexport": Task { await app.covers.export(app.api, to: arg, indexes: nil) }
        default: break
        }
    }

    private static func snapshot(_ path: String, settings: Bool) {
        let windows = NSApp.windows.filter { $0.isVisible && $0.contentView != nil }
        let target: NSWindow? = settings
            ? windows.first { $0.frame.width < 900 && $0.frame.height > 300 }
            : windows.first { $0.frame.width > 900 }
        guard let w = target, let view = w.contentView?.superview ?? w.contentView,
              let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return }
        view.cacheDisplay(in: view.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
    }
}
#endif
