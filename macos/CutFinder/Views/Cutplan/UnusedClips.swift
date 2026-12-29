import SwiftUI

/// The narration one day of the rough cut left out, clip by clip: what is said,
/// why it was left out, and a button that puts it back.
struct UnusedClips: View {
    @Environment(AppState.self) private var app
    let day: UnusedDay
    let play: (UnusedClip, SameClip?) -> Void       // the second one to compare it with
    @State private var silentShown = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text("没用上的 A-roll · \(day.clips.count) 条，共 \(Fmt.clock(day.clips.reduce(0) { $0 + $1.duration_s }))")
                    .font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text)
                Text(source).font(Theme.caption).foregroundStyle(Theme.text3).fixedSize(horizontal: false, vertical: true)
                if day.missing > 0 {
                    Button("补写理由（所有日期）") { Task { await app.writeReasons() } }
                        .buttonStyle(.ghost).disabled(app.cut.busy || app.cut.pending != nil)
                        .help("让模型对照台词逐条写。不改初剪，也不动 Final Cut Pro 项目")
                }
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

    /// Where the reasons come from: nobody can say what the model thought while it cut.
    private var source: LocalizedStringKey {
        if day.missing == day.clips.count { return "用了 \(day.kept) 条。理由来自当时的说明，请以台词和画面为准。" }
        return day.later ? "用了 \(day.kept) 条。理由是事后对照台词补写的，不是剪辑时的想法，请以台词和画面为准。"
            : "用了 \(day.kept) 条。理由是剪完后对照台词写的，请以台词和画面为准。"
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
                UnusedRow(clip: clip) { play(clip, $0) }
                if clip.id != clips.last?.id { Rectangle().fill(Theme.divider).frame(height: 1) }
            }
        }
    }
}

private struct UnusedRow: View {
    @Environment(AppState.self) private var app
    let clip: UnusedClip
    let play: (SameClip?) -> Void
    @State private var whole = false
    @State private var working = false

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Button { play(nil) } label: {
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
                    if let kind { tag(Text(kind), Theme.text2) }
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
                Text(reason).font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(whole || !clip.kind.isEmpty ? nil : 2)
                ForEach(clip.same_as, id: \.name) { kept in
                    Button { play(kept) } label: { Text("和 \(kept.name) 对比播放") }
                        .buttonStyle(.plain).font(Theme.caption).foregroundStyle(Theme.accent)
                }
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

    private var reason: String {
        if clip.reason.isEmpty { return String(localized: "没有写原因") }
        return clip.kind.isEmpty ? String(localized: "原说明：\(clip.reason)") : clip.reason
    }

    private var kind: LocalizedStringKey? {
        switch clip.kind {
        case "repeat": "重复"
        case "better_take": "有更好的一遍"
        case "offtopic": "离题"
        case "pacing": "控制节奏"
        case "quality": "画面或声音问题"
        default: nil
        }
    }

    private func tag(_ text: Text, _ color: Color) -> some View {
        text.font(.system(size: 10, weight: .medium)).foregroundStyle(color)
            .padding(.horizontal, 5).padding(.vertical, 1)
            .background(RoundedRectangle(cornerRadius: 4).fill(color.opacity(0.1)))
            .fixedSize()
    }
}
