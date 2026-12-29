import SwiftUI

/// The narration one day of the rough cut left out, clip by clip: what is said,
/// why it was left out, and a button that puts it back.
struct UnusedClips: View {
    let day: UnusedDay
    let play: (String, String) -> Void       // name, path
    @State private var silentShown = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text("没用上的 A-roll · \(day.clips.count) 条，共 \(Fmt.clock(day.clips.reduce(0) { $0 + $1.duration_s }))")
                    .font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text)
                Text("用了 \(day.kept) 条。理由来自当时的说明，请以台词和画面为准。")
                    .font(Theme.caption).foregroundStyle(Theme.text3)
            }
            section("建议先看", group("look"))
            section("其他", group("other"))
            let silent = group("silent")
            if !silent.isEmpty {
                Button { withAnimation(Theme.animation) { silentShown.toggle() } } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "chevron.down").font(.system(size: 8, weight: .semibold))
                            .rotationEffect(.degrees(silentShown ? 0 : -90))
                        Text("几乎没说话 · \(silent.count) 条")
                    }
                    .font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.text2)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                if silentShown { rows(silent) }
            }
        }
    }

    private func group(_ name: String) -> [UnusedClip] { day.clips.filter { $0.group == name } }

    @ViewBuilder private func section(_ title: LocalizedStringKey, _ clips: [UnusedClip]) -> some View {
        if !clips.isEmpty {
            (Text(title) + Text(verbatim: " · \(clips.count)")).font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.text2)
            rows(clips)
        }
    }

    private func rows(_ clips: [UnusedClip]) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(clips) { clip in
                UnusedRow(clip: clip) { play(clip.name, clip.path) }
                if clip.id != clips.last?.id { Rectangle().fill(Theme.divider).frame(height: 1) }
            }
        }
    }
}

private struct UnusedRow: View {
    @Environment(AppState.self) private var app
    let clip: UnusedClip
    let play: () -> Void
    @State private var whole = false
    @State private var working = false

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Button(action: play) {
                Theme.fieldBG.frame(width: 96, height: 54)
                    .overlay { LocalImage(path: app.clips.first { $0.id == clip.clip_id }?.thumbnail_path) }
                    .overlay {
                        Image(systemName: "play.fill").font(.system(size: 11)).foregroundStyle(.white)
                            .padding(7).background(Circle().fill(.black.opacity(0.45)))
                    }
                    .clipShape(RoundedRectangle(cornerRadius: 6))
            }
            .buttonStyle(.plain)
            .help("播放")
            .accessibilityLabel(Text("播放 \(clip.name)"))
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(verbatim: clip.name).font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text)
                    Text(verbatim: "\(clip.time)  \(Fmt.clock(clip.duration_s))")
                        .font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                    if clip.doubtful { tag(Text("理由存疑"), Theme.warning) }
                    if !clip.used_in.isEmpty {
                        tag(Text("第 \(clip.used_in.map(String.init).joined(separator: "、")) 版用过"), Theme.text2)
                    }
                }
                Text(clip.text.isEmpty ? String(localized: "（没有识别到台词）") : clip.text)
                    .font(.system(size: 12)).foregroundStyle(Theme.text)
                    .lineLimit(whole ? nil : 2)
                    .onTapGesture { whole.toggle() }
                    .help(whole ? "点一下收起" : "点一下看完整台词")
                Text(clip.reason.isEmpty ? String(localized: "没有写原因") : String(localized: "原说明：\(clip.reason)"))
                    .font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(whole ? nil : 2)
            }
            .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            Button {
                working = true
                Task { defer { working = false }; await app.setAddedBack(clip, !clip.added) }
            } label: {
                Text(clip.added ? "已加回 · 撤销" : "加回").fixedSize()
            }
            .buttonStyle(.ghost(active: clip.added))
            .disabled(working || app.cut.busy)
            .help(clip.added ? "从初剪里拿掉" : "按拍摄时间放进初剪，其他镜头不变")
        }
        .padding(.vertical, 8)
    }

    private func tag(_ text: Text, _ color: Color) -> some View {
        text.font(.system(size: 10, weight: .medium)).foregroundStyle(color)
            .padding(.horizontal, 5).padding(.vertical, 1)
            .background(RoundedRectangle(cornerRadius: 4).fill(color.opacity(0.1)))
            .fixedSize()
    }
}
