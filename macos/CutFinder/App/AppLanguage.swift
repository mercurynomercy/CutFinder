import AppKit

/// Interface language. Stored as the app's own `AppleLanguages` override (the same key
/// System Settings → Language & Region → Applications writes), so it applies on next launch.
enum AppLanguage: String, CaseIterable, Identifiable {
    case system, zh = "zh-Hans", en
    var id: String { rawValue }

    private static let key = "AppleLanguages"

    /// The user's explicit choice; `.system` when the app follows the macOS language list.
    static var current: AppLanguage {
        let own = UserDefaults.standard.persistentDomain(forName: Bundle.main.bundleIdentifier ?? "")?[key] as? [String]
        return own?.first.flatMap(AppLanguage.init(rawValue:)) ?? .system
    }

    static func set(_ lang: AppLanguage) {
        if lang == .system { UserDefaults.standard.removeObject(forKey: key) }
        else { UserDefaults.standard.set([lang.rawValue], forKey: key) }
    }

    /// Language the UI is showing right now, as the backend's `ui_language` ("en" | "zh"),
    /// so the rough-cut director's own messages match the interface.
    static var backendCode: String {
        Bundle.main.preferredLocalizations.first?.hasPrefix("en") == true ? "en" : "zh"
    }

    /// Quit, then reopen once this process has exited (the engine is stopped on the way out).
    static func relaunch() {
        let pid = ProcessInfo.processInfo.processIdentifier
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/sh")
        p.arguments = ["-c", "while kill -0 \(pid) 2>/dev/null; do sleep 0.2; done; open \"$0\"", Bundle.main.bundlePath]
        try? p.run()
        NSApp.terminate(nil)
    }
}
