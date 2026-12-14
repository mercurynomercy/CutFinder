import SwiftUI

/// All jobs (newest first), polled by AppState every 2 s.
struct JobsView: View {
    @Environment(AppState.self) private var app

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("任务队列").font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.text)
                Text("\(app.jobs.count)").font(Theme.caption).foregroundStyle(Theme.text3)
                Spacer()
                Button(app.jobsPaused ? "恢复处理" : "暂停全部") { app.togglePauseAll() }
                    .buttonStyle(.ghost(active: app.jobsPaused))
                Button {
                    app.scan()
                } label: { Label("扫描", systemImage: "viewfinder") }
                    .buttonStyle(.primary).disabled(app.scanning)
            }
            .padding(.horizontal, 20).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)

            if app.jobsPaused {
                HStack(spacing: 8) {
                    Image(systemName: "pause.circle.fill").foregroundStyle(Theme.warning)
                    Text("任务处理已暂停：当前项目处理完后，其余任务会一直排队。").font(Theme.body).foregroundStyle(Theme.text)
                    Spacer()
                    Button("恢复处理") { app.togglePauseAll() }.buttonStyle(.primary)
                }
                .padding(.horizontal, 20).padding(.vertical, 10)
                .background(Theme.warning.opacity(0.08))
            }

            if app.jobs.isEmpty {
                EmptyStateView(icon: "tray", title: String(localized: "还没有任务"), detail: String(localized: "扫描、重新分析、关键帧、字幕和封面任务都会出现在这里。"))
            } else {
                ScrollView {
                    LazyVStack(spacing: 8) {
                        ForEach(app.jobs) { JobRow(job: $0) }
                    }
                    .padding(20)
                }
            }
        }
        .background(Theme.mainBG)
    }
}

private struct JobRow: View {
    @Environment(AppState.self) private var app
    let job: JobItem
    @State private var busy = false

    private var pausedQueued: Bool { app.jobsPaused && (job.status == "queued" || job.status == "pending") }

    private var color: Color {
        if pausedQueued { return Theme.warning }
        switch job.status {
        case "running": return Theme.accent
        case "paused": return Theme.warning
        case "done": return Theme.success
        case "failed": return Theme.error
        default: return Theme.text3
        }
    }

    var body: some View {
        HStack(alignment: .center, spacing: 14) {
            Text("#\(job.id)").font(Theme.mono(12)).foregroundStyle(Theme.text3).frame(width: 44, alignment: .leading)
            Text(job.kindLabel)
                .font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.accent)
                .padding(.horizontal, 8).padding(.vertical, 3)
                .background(Capsule().fill(Theme.accentLight))
                .frame(width: 80, alignment: .leading)
            HStack(spacing: 5) {
                Circle().fill(color).frame(width: 7, height: 7)
                Text(pausedQueued ? String(localized: "已暂停") : job.statusLabel).font(.system(size: 12, weight: .medium)).foregroundStyle(color)
            }
            .frame(width: 80, alignment: .leading)

            VStack(alignment: .leading, spacing: 4) {
                if !(job.total == 0 && job.status == "done") {
                    HStack(spacing: 8) {
                        ProgressBar(value: job.progress, color: color)
                        Text("\(job.done)/\(job.total)").font(Theme.mono(11)).foregroundStyle(Theme.text2)
                        if job.failed > 0 { Text("失败 \(job.failed)").font(Theme.caption).foregroundStyle(Theme.error) }
                    }
                } else {
                    Text("没有新素材").font(Theme.caption).foregroundStyle(Theme.text3)
                }
                if job.status == "failed", let e = job.error, !e.isEmpty {
                    Text(e).font(Theme.caption).foregroundStyle(Theme.error).lineLimit(2).help(e).textSelection(.enabled)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            Text(Fmt.dateTime(job.started_at)).font(Theme.caption.monospacedDigit()).foregroundStyle(Theme.text3).lineLimit(1).fixedSize()

            HStack(spacing: 4) {
                if job.status == "paused" && job.kind != "reanalyze" && job.kind != "cover" {
                    Button("继续") { act { try await app.api.resumeJob(job.id) } }.buttonStyle(.ghost)
                }
                if job.failed > 0 {
                    Button("重试失败项") { act { try await app.api.retryJob(job.id) } }.buttonStyle(.ghost)
                }
                Button(job.isActive ? "取消" : "删除") { act { try await app.api.deleteJob(job.id) } }
                    .buttonStyle(.ghost)
            }
            .disabled(busy)
            .frame(width: 170, alignment: .trailing)
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
        .card(radius: Theme.rSmall)
    }

    private func act(_ f: @escaping () async throws -> Void) {
        busy = true
        Task {
            defer { busy = false }
            do { try await f() } catch { app.report(error) }
            await app.refreshJobs()
        }
    }
}
