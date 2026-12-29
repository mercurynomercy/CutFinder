import AVKit
import SwiftUI

/// The cuts the assistant wants to make. Nothing happens before the user applies
/// them; unticked ones are left out. The answer is sent as ordinary message text.
struct EditListCard: View {
    let edits: [TimelineEdit]
    let options: [String]       // apply, cancel
    let preview: (Int) async throws -> URL
    let send: (String) -> Void
    @Environment(AppState.self) private var app
    @State private var left: Set<Int> = []       // unticked
    @State private var loading: Int?
    @State private var playing: Playing?

    private struct Playing: Identifiable {
        let id: Int
        let url: URL
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(edits.enumerated()), id: \.offset) { i, edit in row(i, edit) }
            HStack(spacing: 8) {
                Button(options.first ?? "") { send(answer) }
                    .buttonStyle(.primary)
                    .disabled(left.count == edits.count)
                Button(options.last ?? "") { send(options.last ?? "") }
                    .buttonStyle(.ghost)
                Spacer()
                Text("也可以直接说哪里要改").font(Theme.caption).foregroundStyle(Theme.text3)
            }
            .padding(.top, 2)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.rMedium).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
    }

    private func row(_ i: Int, _ edit: TimelineEdit) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Toggle(isOn: Binding(get: { !left.contains(i) }, set: { if $0 { left.remove(i) } else { left.insert(i) } })) {
                Text(verbatim: "\(i + 1). \(edit.label)")
            }
            .toggleStyle(.checkbox).labelsHidden()
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: "\(i + 1). \(edit.label)").font(Theme.body).foregroundStyle(Theme.text)
                if !edit.words.isEmpty {
                    Text(edit.words).font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(3).help(edit.words)
                }
                if !edit.warning.isEmpty {
                    Label(edit.warning, systemImage: "exclamationmark.triangle")
                        .font(Theme.caption).foregroundStyle(Theme.warning)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            .opacity(left.contains(i) ? 0.45 : 1)
            Spacer(minLength: 4)
            if !edit.sides.isEmpty {
                Button { play(i) } label: {
                    Label("试听", systemImage: loading == i ? "hourglass" : "play.fill")
                }
                .buttonStyle(.ghost)
                .disabled(loading != nil)
                .help("播放剪口前后各 2 秒（只有主画面和它的声音，没有音乐和特效）")
                .popover(item: Binding(get: { playing?.id == i ? playing : nil }, set: { playing = $0 })) { p in
                    CutPlayer(url: p.url).frame(width: 480, height: 270)
                }
            }
        }
        .textSelection(.enabled)
    }

    /// "应用", or "应用：1、3" when some are left out.
    private var answer: String {
        let apply = options.first ?? ""
        guard !left.isEmpty else { return apply }
        return "\(apply)：" + edits.indices.filter { !left.contains($0) }.map { "\($0 + 1)" }.joined(separator: "、")
    }

    private func play(_ i: Int) {
        loading = i
        Task {
            defer { loading = nil }
            do { playing = Playing(id: i, url: try await preview(i)) } catch { app.report(error, String(localized: "试听没有做出来")) }
        }
    }
}

struct CutPlayer: NSViewRepresentable {
    let url: URL
    var start = 0.0
    var plays = true

    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.controlsStyle = .inline
        view.player = AVPlayer(url: url)
        if start > 0 { view.player?.seek(to: CMTime(seconds: start, preferredTimescale: 600)) }
        if plays { view.player?.play() }
        return view
    }

    func updateNSView(_ view: AVPlayerView, context: Context) {}

    static func dismantleNSView(_ view: AVPlayerView, coordinator: ()) { view.player?.pause() }
}
