import AppKit
import SwiftUI

struct ClipCard: View {
    @Environment(AppState.self) private var app
    let clip: ClipSummary
    @State private var hovering = false

    private var selected: Bool { app.selectedClipID == clip.id }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            thumbnail
            info
        }
        .background(Theme.card, in: RoundedRectangle(cornerRadius: Theme.rMedium))
        .clipShape(RoundedRectangle(cornerRadius: Theme.rMedium))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium)
            .strokeBorder(selected ? Theme.accent : Theme.cardBorder, lineWidth: selected ? 2 : 1))
        .shadow(color: Color(hex: 0x101828, alpha: hovering ? 0.10 : 0.04), radius: hovering ? 8 : 1, y: hovering ? 4 : 1)
        .contentShape(RoundedRectangle(cornerRadius: Theme.rMedium))
        .onHover { hovering = $0 }
        .animation(.easeOut(duration: 0.15), value: hovering)
        .onTapGesture(count: 2) { app.open(clip.playablePath) }
        .simultaneousGesture(TapGesture().onEnded { app.selectedClipID = clip.id })
        .contextMenu {
            Button(clip.roll == .photo ? "打开照片" : "播放视频") { app.open(clip.playablePath) }
            Button("在 Finder 中显示") { app.reveal(clip.playablePath) }
            Button("拷贝路径") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(clip.playablePath, forType: .string)
            }
        }
    }

    private var thumbnail: some View {
        Color.clear
            .aspectRatio(16 / 9, contentMode: .fit)
            .overlay { LocalImage(path: clip.thumbnail_path).scaleEffect(hovering ? 1.02 : 1) }
            .clipped()
            .overlay(alignment: .topLeading) { RollBadge(roll: clip.roll).padding(6) }
            .overlay(alignment: .topTrailing) {
                if clip.has_keyframes == true {
                    Image(systemName: "sparkles")
                        .font(.system(size: 10, weight: .semibold)).foregroundStyle(.white)
                        .padding(4).background(Circle().fill(.black.opacity(0.55)))
                        .padding(6)
                        .help("已有关键帧建议")
                }
            }
            .overlay(alignment: .bottomTrailing) {
                if clip.roll != .photo, let d = clip.duration_s {
                    Text(Fmt.clock(d)).font(.system(size: 11, weight: .medium).monospacedDigit())
                        .foregroundStyle(.white)
                        .padding(.horizontal, 5).padding(.vertical, 2)
                        .background(RoundedRectangle(cornerRadius: 4).fill(.black.opacity(0.7)))
                        .padding(6)
                }
            }
            .overlay(alignment: .bottomLeading) {
                if clip.status == "partial" {
                    Label("待重新分析", systemImage: "exclamationmark.triangle.fill")
                        .font(.system(size: 10, weight: .semibold)).foregroundStyle(.black)
                        .padding(.horizontal, 5).padding(.vertical, 2)
                        .background(RoundedRectangle(cornerRadius: 4).fill(Color(hex: 0xFBBF24)))
                        .padding(6)
                        .help("AI 分析未完成，可在详情中重新分析")
                }
            }
            .overlay {
                if hovering {
                    Button { app.open(clip.playablePath) } label: {
                        Image(systemName: clip.roll == .photo ? "arrow.up.left.and.arrow.down.right" : "play.fill")
                            .font(.system(size: 16, weight: .semibold)).foregroundStyle(.white)
                            .frame(width: 42, height: 42)
                            .background(Circle().fill(.black.opacity(0.55)))
                    }
                    .buttonStyle(.plain)
                    .help(clip.roll == .photo ? "打开照片" : "播放视频（双击卡片也可以）")
                }
            }
    }

    private var info: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(clip.displayName)
                .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text)
                .lineLimit(1).truncationMode(.middle)
                .help(clip.playablePath)
            if let t = clip.text {
                Text(t).font(.system(size: 11)).foregroundStyle(Theme.text2).lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            let tags = clip.tagNames
            if !tags.isEmpty {
                HStack(spacing: 4) {
                    ForEach(tags.prefix(3), id: \.self) { t in
                        Text(t).font(.system(size: 10)).foregroundStyle(Theme.text2).lineLimit(1)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(RoundedRectangle(cornerRadius: 4).fill(Theme.fieldBG))
                    }
                    if tags.count > 3 { Text("+\(tags.count - 3)").font(.system(size: 10)).foregroundStyle(Theme.text3) }
                }
            }
            Spacer(minLength: 0)
            if let d = clip.captureDate {
                Text(Fmt.shortDateTime(d))
                    .font(.system(size: 10).monospacedDigit()).foregroundStyle(Theme.text3)
                    .frame(maxWidth: .infinity, alignment: .trailing)
            }
        }
        .padding(.horizontal, 10).padding(.vertical, 8)
        .frame(height: 104, alignment: .top)
    }
}
