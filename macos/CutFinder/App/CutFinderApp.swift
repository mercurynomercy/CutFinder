import AppKit
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate {
    var state: AppState?
    private var signalSources: [DispatchSourceSignal] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.appearance = NSAppearance(named: .aqua)  // fixed light theme
        // SIGTERM / SIGINT also go through the normal quit path so the backend is stopped.
        for sig in [SIGTERM, SIGINT] {
            signal(sig, SIG_IGN)
            let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            src.setEventHandler { NSApp.terminate(nil) }
            src.resume()
            signalSources.append(src)
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) {
        state?.backend.stopSync()
    }
}

@main
struct CutFinderApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @State private var state = AppState()

    var body: some Scene {
        WindowGroup("CutFinder") {
            RootView()
                .environment(state)
                .preferredColorScheme(.light)
                .frame(minWidth: 1100, minHeight: 700)
                .onAppear {
                    guard delegate.state == nil else { return }
                    delegate.state = state
                    state.start()
                    #if DEBUG
                    DebugHooks.install(state)
                    #endif
                }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1440, height: 900)
        .commands { AppCommands(state: state) }

        Settings {
            SettingsView()
                .environment(state)
                .preferredColorScheme(.light)
        }
    }
}

struct AppCommands: Commands {
    let state: AppState

    var body: some Commands {
        CommandGroup(replacing: .newItem) {
            Button("扫描新素材") { state.scan() }
                .keyboardShortcut("r", modifiers: .command)
                .disabled(!state.backend.status.isReady || state.scanning)
            Button("切换素材库…") { state.chooseLibrary() }
                .disabled(!state.backend.status.isReady)
        }
        CommandGroup(after: .sidebar) {
            ForEach(NavTab.allCases) { t in
                Button(t.title) { state.tab = t }
                    .keyboardShortcut(KeyEquivalent(Character("\(t.rawValue)")), modifiers: .command)
            }
            Divider()
            Button(state.showFilters ? "隐藏筛选栏" : "显示筛选栏") { withAnimation(Theme.animation) { state.showFilters.toggle() } }
                .keyboardShortcut("\\", modifiers: .command)
        }
        CommandMenu("服务") {
            Button("重启服务") { Task { await state.backend.restart() } }
            Divider()
            Button("打开服务日志文件") { NSWorkspace.shared.open(state.backend.logFileURL) }
            if let lib = state.libraryPath, !lib.isEmpty {
                Button("在 Finder 中显示素材库") { NSWorkspace.shared.open(URL(fileURLWithPath: lib)) }
            }
        }
    }
}
