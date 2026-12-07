import SwiftUI

/// Shown until the local engine answers: provisioning progress, starting, or an error.
struct BackendStatusView: View {
    @Environment(AppState.self) private var app
    @State private var showLog = false

    private var backend: BackendManager { app.backend }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                Logo()
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.text)
                    Text(subtitle).font(Theme.body).foregroundStyle(Theme.text2)
                }
            }

            if backend.status == .provisioning || !backend.steps.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(ProvisionStep.allCases, id: \.self) { step in
                        StepRow(title: step.title, status: backend.steps[step] ?? .waiting)
                    }
                }
                .padding(14).card()
            }

            if case .error(let msg) = backend.status {
                Text(msg)
                    .font(.system(size: 12)).foregroundStyle(Theme.error)
                    .textSelection(.enabled)
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.error.opacity(0.06)))
                HStack {
                    Button("重试") { Task { await backend.restart() } }.buttonStyle(.primary)
                    Button("打开日志") { NSWorkspace.shared.open(backend.logFileURL) }
                }
            } else {
                ProgressView().controlSize(.small)
            }

            if !backend.setupLog.isEmpty {
                DisclosureGroup("安装日志", isExpanded: $showLog) {
                    ScrollView {
                        Text(backend.setupLog.suffix(200).joined(separator: "\n"))
                            .font(Theme.mono(11)).foregroundStyle(Theme.text2)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(height: 180)
                }
                .font(Theme.body)
            }
        }
        .frame(width: 520)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var title: String {
        switch backend.status {
        case .provisioning: String(localized: "正在准备运行环境")
        case .error: String(localized: "本地服务未就绪")
        default: String(localized: "正在启动本地服务")
        }
    }

    private var subtitle: String {
        switch backend.status {
        case .provisioning: String(localized: "首次启动需要安装依赖，之后会快很多。")
        case .error: String(localized: "可以重试，或查看日志排查问题。")
        default: backend.isDevMode ? String(localized: "开发模式：使用仓库内的 backend/") : String(localized: "所有处理都在本机完成。")
        }
    }
}

private struct StepRow: View {
    let title: String
    let status: StepStatus
    var body: some View {
        HStack(spacing: 8) {
            icon.frame(width: 16)
            Text(title).font(Theme.body).foregroundStyle(Theme.text)
            Spacer()
            if case .failed(let m) = status { Text(m).font(Theme.caption).foregroundStyle(Theme.error).lineLimit(1) }
            if case .guide(let m) = status { Text(m).font(Theme.caption).foregroundStyle(Theme.warning).lineLimit(2) }
        }
    }

    @ViewBuilder private var icon: some View {
        switch status {
        case .waiting: Image(systemName: "circle").foregroundStyle(Theme.text3)
        case .running: ProgressView().controlSize(.mini)
        case .done: Image(systemName: "checkmark.circle.fill").foregroundStyle(Theme.success)
        case .skipped: Image(systemName: "checkmark.circle").foregroundStyle(Theme.text3)
        case .guide: Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(Theme.warning)
        case .failed: Image(systemName: "xmark.circle.fill").foregroundStyle(Theme.error)
        }
    }
}

/// No library bound yet.
struct LibraryOnboardingView: View {
    @Environment(AppState.self) private var app

    var body: some View {
        VStack(spacing: 14) {
            Image(systemName: "folder.badge.plus").font(.system(size: 44, weight: .light)).foregroundStyle(Theme.accent)
            Text("选择素材库").font(.system(size: 18, weight: .semibold)).foregroundStyle(Theme.text)
            Text("素材库是整理后副本的存放位置（按「日期 / A-roll·B-roll」归档），目录数据也保存在这里。原始文件始终只读，不会被移动或修改。")
                .font(Theme.body).foregroundStyle(Theme.text2)
                .multilineTextAlignment(.center).frame(maxWidth: 420)
            Button("选择文件夹…") { app.chooseLibrary() }.buttonStyle(.primary)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}
