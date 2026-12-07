import SwiftUI

/// Tails the engine's in-memory log buffer (GET /api/logs?after=…) while visible.
struct LogsView: View {
    @Environment(AppState.self) private var app

    enum Level: String, CaseIterable { case all, info, warn, error, scan }

    @State private var logs: [LogEntry] = []
    @State private var after = 0
    @State private var live = true
    @State private var level: Level = .all
    private let maxLines = 2000

    private var shown: [LogEntry] {
        level == .all ? logs : logs.filter { Self.bucket($0.level) == level }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("后端日志").font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.text)
                Spacer()
                PillSegmented(items: [(Level.all, String(localized: "全部")), (.info, "INFO"), (.warn, "WARN"), (.error, "ERROR"), (.scan, String(localized: "扫描"))],
                              selection: $level)
                    .frame(width: 330)
                Button(live ? "实时" : "已暂停") { live.toggle() }.buttonStyle(.ghost(active: live))
                Button("清空") { logs = [] }.buttonStyle(.ghost)
                Button("打开日志文件") { NSWorkspace.shared.open(app.backend.logFileURL) }.buttonStyle(.ghost)
            }
            .padding(.horizontal, 20).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)

            if shown.isEmpty {
                EmptyStateView(icon: "text.alignleft", title: logs.isEmpty ? String(localized: "暂无日志") : String(localized: "没有匹配的日志"))
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 1) {
                            ForEach(shown) { LogRow(e: $0) }
                        }
                        .padding(.vertical, 8)
                        .textSelection(.enabled)
                    }
                    .onChange(of: logs.last?.seq) { _, seq in
                        if live, let seq, shown.last?.seq == seq { proxy.scrollTo(seq, anchor: .bottom) }
                    }
                }
            }
        }
        .background(Theme.mainBG)
        .task(id: live) {
            guard live else { return }
            while !Task.isCancelled {
                if let r = try? await app.api.logs(after: after), !r.logs.isEmpty {
                    after = r.last_seq
                    logs.append(contentsOf: r.logs)
                    if logs.count > maxLines { logs.removeFirst(logs.count - maxLines) }
                }
                try? await Task.sleep(for: .seconds(1.5))
            }
        }
    }

    static func bucket(_ level: String) -> Level {
        switch level.uppercased() {
        case "WARNING", "WARN": .warn
        case "ERROR", "CRITICAL": .error
        case "SCAN": .scan
        default: .info
        }
    }
}

private struct LogRow: View {
    let e: LogEntry

    private var color: Color {
        switch LogsView.bucket(e.level) {
        case .error: Theme.error
        case .warn: Theme.warning
        case .scan: Theme.success
        default: Theme.accent
        }
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(Date(timeIntervalSince1970: e.time).formatted(.dateTime.hour(.twoDigits(amPM: .omitted)).minute().second()))
                .foregroundStyle(Theme.text3)
            Text(e.level.uppercased())
                .font(Theme.mono(10).weight(.semibold)).foregroundStyle(color)
                .frame(width: 62, alignment: .leading)
            Text(e.name).foregroundStyle(Theme.text3).lineLimit(1).frame(width: 170, alignment: .leading)
            Text(e.message).foregroundStyle(Theme.text).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .font(Theme.mono(11))
        .padding(.horizontal, 20).padding(.vertical, 2)
        .id(e.seq)
    }
}
