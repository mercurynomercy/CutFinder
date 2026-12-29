import SwiftUI

struct RootView: View {
    @Environment(AppState.self) private var app
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        @Bindable var app = app
        HStack(spacing: 0) {
            IconRail()
            Rectangle().fill(Theme.divider).frame(width: 1)
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(Theme.mainBG)
        .ignoresSafeArea()
        .overlay(alignment: .topTrailing) {
            if let t = app.toast {
                ToastView(n: t)
                    .padding(.top, 16).padding(.trailing, 16)
                    .transition(.move(edge: .top).combined(with: .opacity))
                    .onTapGesture { app.toast = nil }
            }
        }
        .animation(.spring(duration: 0.3), value: app.toast)
        .onChange(of: app.settingsRequest) { openSettings() }
        .sheet(isPresented: $app.showCutSettings) { CutplanSettingsSheet() }
        .sheet(isPresented: $app.showMemory) { MemorySheet() }
        .alert("任务处理已暂停", isPresented: $app.confirmResumeBeforeScan) {
            Button("恢复并扫描") { app.resumeAndScan() }
            Button("取消", role: .cancel) {}
        } message: {
            Text("任务队列当前处于暂停状态。要先恢复处理，再开始扫描吗？")
        }
    }

    @ViewBuilder private var content: some View {
        if !app.backend.status.isReady {
            BackendStatusView()
        } else if app.libraryPath == nil {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if app.libraryPath == "" && app.tab == .library {
            LibraryOnboardingView()
        } else {
            switch app.tab {
            case .library: LibraryView()
            case .jobs: JobsView()
            case .logs: LogsView()
            case .cutplan: CutplanView()
            case .subtitles: SubtitlesView()
            case .covers: CoversView()
            case .effects: EffectsView()
            case .sounds: SoundsView()
            }
        }
    }
}
