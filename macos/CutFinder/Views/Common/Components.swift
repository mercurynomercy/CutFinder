import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// Top-right toast.
struct ToastView: View {
    let n: AppNotification
    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: n.kind.icon).foregroundStyle(n.kind.color).font(.system(size: 15))
            VStack(alignment: .leading, spacing: 2) {
                Text(n.title).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                if !n.detail.isEmpty {
                    Text(n.detail).font(.system(size: 12)).foregroundStyle(Theme.text2).lineLimit(4)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(12)
        .frame(width: 320)
        .card(radius: Theme.rMedium, composer: true)
    }
}

extension AppNotification.Kind {
    var icon: String {
        switch self {
        case .success: "checkmark.circle.fill"
        case .info: "info.circle.fill"
        case .warning: "exclamationmark.triangle.fill"
        case .error: "xmark.octagon.fill"
        }
    }
    var color: Color {
        switch self {
        case .success: Theme.success
        case .info: Theme.accent
        case .warning: Theme.warning
        case .error: Theme.error
        }
    }
}

struct SearchField: View {
    @Binding var text: String
    var placeholder = String(localized: "搜索")
    var focused: FocusState<Bool>.Binding?
    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").font(.system(size: 12)).foregroundStyle(Theme.text3)
            Group {
                if let focused { TextField(placeholder, text: $text).focused(focused) }
                else { TextField(placeholder, text: $text) }
            }
            .textFieldStyle(.plain).font(.system(size: 13))
            if !text.isEmpty {
                Button { text = "" } label: { Image(systemName: "xmark.circle.fill").foregroundStyle(Theme.text3) }
                    .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 10).frame(height: 30)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
    }
}

struct IconButton: View {
    let icon: String
    var active = false
    var help: String = ""
    var size: CGFloat = 28
    let action: () -> Void
    @State private var hovering = false
    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 14))
                .foregroundStyle(active ? Theme.accent : Theme.text2)
                .frame(width: size, height: size)
                .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(active ? Theme.accentLight : hovering ? Theme.hover : .clear))
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .help(help)
    }
}

/// Uppercase-ish small section label.
struct FieldLabel: View {
    let title: String
    var trailing: String?
    var body: some View {
        HStack {
            Text(title).font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.text3)
            Spacer()
            if let trailing { Text(trailing).font(.system(size: 11)).foregroundStyle(Theme.text3) }
        }
    }
}

struct SectionTitle: View {
    let title: String
    var icon: String?
    var body: some View {
        HStack(spacing: 6) {
            if let icon { Image(systemName: icon).foregroundStyle(Theme.text2) }
            Text(title).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
        }
    }
}

/// Capsule segmented control.
struct PillSegmented<T: Hashable>: View {
    let items: [(T, String)]
    @Binding var selection: T
    var body: some View {
        HStack(spacing: 2) {
            ForEach(items, id: \.0) { item in
                Text(item.1)
                    .font(.system(size: 12, weight: selection == item.0 ? .semibold : .regular))
                    .foregroundStyle(selection == item.0 ? Theme.text : Theme.text2)
                    .frame(maxWidth: .infinity).frame(height: 24)
                    .background(Capsule().fill(selection == item.0 ? Theme.card : .clear)
                        .shadow(color: .black.opacity(selection == item.0 ? 0.06 : 0), radius: 1, y: 1))
                    .contentShape(Capsule())
                    .onTapGesture { withAnimation(.easeOut(duration: 0.15)) { selection = item.0 } }
            }
        }
        .padding(2)
        .background(Capsule().fill(Theme.fieldBG))
    }
}

/// Small solid badge for the roll type (A / B / photo).
struct RollBadge: View {
    let roll: RollType?
    var body: some View {
        if let roll {
            Text(roll.label)
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 6).padding(.vertical, 2)
                .background(RoundedRectangle(cornerRadius: 4).fill(roll.color))
        }
    }
}

extension RollType {
    var color: Color {
        switch self {
        case .a: Theme.rollA
        case .b: Theme.rollB
        case .photo: Theme.rollPhoto
        }
    }
    var icon: String {
        switch self {
        case .a: "mic.fill"
        case .b: "film"
        case .photo: "photo"
        }
    }
}

/// Tag chip; `manual` tags (user corrections) get the accent tint.
struct TagChip: View {
    let name: String
    var manual = false
    var selected = false
    var onRemove: (() -> Void)?
    var body: some View {
        HStack(spacing: 4) {
            Text(name).lineLimit(1)
            if let onRemove {
                Button(action: onRemove) { Image(systemName: "xmark").font(.system(size: 8, weight: .bold)) }
                    .buttonStyle(.plain)
                    .foregroundStyle(Theme.text3)
                    .help("移除标签 \(name)")
            }
        }
        .font(.system(size: 11, weight: .medium))
        .foregroundStyle(selected || manual ? Theme.accent : Theme.text2)
        .padding(.horizontal, 8).padding(.vertical, 3)
        .background(Capsule().fill(selected || manual ? Theme.accentLight : Theme.fieldBG))
        .overlay(Capsule().strokeBorder(selected ? Theme.accent.opacity(0.5) : .clear))
    }
}

/// Simple wrapping layout for chips.
struct FlowLayout: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let rows = arrange(subviews, width: proposal.width ?? .infinity)
        return CGSize(width: proposal.width ?? rows.map(\.width).max() ?? 0, height: rows.last.map { $0.y + $0.height } ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for row in arrange(subviews, width: bounds.width) {
            var x = bounds.minX
            for i in row.items {
                let s = subviews[i].sizeThatFits(.unspecified)
                subviews[i].place(at: CGPoint(x: x, y: bounds.minY + row.y), proposal: ProposedViewSize(width: min(s.width, bounds.width), height: s.height))
                x += min(s.width, bounds.width) + spacing
            }
        }
    }

    private struct Row { var items: [Int] = []; var y: CGFloat = 0; var width: CGFloat = 0; var height: CGFloat = 0 }

    private func arrange(_ subviews: Subviews, width: CGFloat) -> [Row] {
        var rows: [Row] = []
        var cur = Row()
        for (i, v) in subviews.enumerated() {
            let s = v.sizeThatFits(.unspecified)
            let w = min(s.width, width)
            if !cur.items.isEmpty && cur.width + spacing + w > width {
                rows.append(cur)
                cur = Row(y: cur.y + cur.height + spacing)
            }
            cur.width += (cur.items.isEmpty ? 0 : spacing) + w
            cur.height = max(cur.height, s.height)
            cur.items.append(i)
        }
        if !cur.items.isEmpty { rows.append(cur) }
        return rows
    }
}

// MARK: - Images

/// Decoded-thumbnail cache keyed by path + mtime (thumbnails can be rewritten in place).
final class ThumbnailCache {
    static let shared = ThumbnailCache()
    private let cache = NSCache<NSString, NSImage>()

    func cached(_ key: String) -> NSImage? { cache.object(forKey: key as NSString) }
    func store(_ img: NSImage, _ key: String) { cache.setObject(img, forKey: key as NSString) }

    nonisolated static func key(for path: String) -> String {
        let mod = (try? FileManager.default.attributesOfItem(atPath: path)[.modificationDate] as? Date)?.timeIntervalSince1970 ?? 0
        return "\(path)#\(mod)"
    }
}

/// Image read straight from disk (thumbnails live under `<library>/.cutfinder/thumbnails`).
struct LocalImage: View {
    let path: String?
    var contentMode: ContentMode = .fill
    @State private var image: NSImage?

    var body: some View {
        ZStack {
            Theme.thumbBG
            if let image {
                Image(nsImage: image).resizable().aspectRatio(contentMode: contentMode)
            } else {
                Image(systemName: "film").font(.system(size: 22, weight: .light)).foregroundStyle(Theme.text3)
            }
        }
        .task(id: path) { await load() }
    }

    private func load() async {
        guard let path, !path.isEmpty else { image = nil; return }
        let key = await Task.detached { ThumbnailCache.key(for: path) }.value
        if let hit = ThumbnailCache.shared.cached(key) { image = hit; return }
        let img = await Task.detached { NSImage(contentsOfFile: path) }.value
        if let img { ThumbnailCache.shared.store(img, key) }
        image = img
    }
}

/// Image fetched over HTTP from the local engine (no caching — frames change on regeneration).
struct RemoteImage: View {
    let url: URL
    @State private var image: NSImage?

    var body: some View {
        ZStack {
            Theme.thumbBG
            if let image { Image(nsImage: image).resizable().aspectRatio(contentMode: .fill) }
        }
        .task(id: url) {
            guard let (d, r) = try? await URLSession.shared.data(from: url),
                  (r as? HTTPURLResponse)?.statusCode == 200 else { return }
            image = NSImage(data: d)
        }
    }
}

// MARK: - Panels / formatting

enum Panels {
    static func chooseDirectory(title: String, start: URL? = nil) -> URL? {
        let p = NSOpenPanel()
        p.canChooseDirectories = true; p.canChooseFiles = false; p.canCreateDirectories = true
        p.allowsMultipleSelection = false
        p.message = title; p.prompt = String(localized: "选择")
        if let start { p.directoryURL = start }
        return p.runModal() == .OK ? p.url : nil
    }

    static func chooseImages() -> [URL] {
        let p = NSOpenPanel()
        p.canChooseDirectories = false; p.canChooseFiles = true
        p.allowsMultipleSelection = true
        p.allowedContentTypes = [.image]
        return p.runModal() == .OK ? p.urls : []
    }

    /// Audio or video files.
    static func chooseMedia(many: Bool) -> [URL] {
        let p = NSOpenPanel()
        p.canChooseDirectories = false; p.canChooseFiles = true
        p.allowsMultipleSelection = many
        p.allowedContentTypes = [.audio, .movie]
        return p.runModal() == .OK ? p.urls : []
    }

    static func chooseFinalCutLibrary() -> URL? {
        let p = NSOpenPanel()
        p.canChooseDirectories = false; p.canChooseFiles = true
        p.allowsMultipleSelection = false
        // A library is a package, which the panel treats as a file.
        if let type = UTType(filenameExtension: "fcpbundle", conformingTo: .package) { p.allowedContentTypes = [type] }
        p.directoryURL = FileManager.default.urls(for: .moviesDirectory, in: .userDomainMask).first
        p.message = String(localized: "选择 Final Cut Pro 资源库"); p.prompt = String(localized: "选择")
        return p.runModal() == .OK ? p.url : nil
    }
}

enum Fmt {
    static func clock(_ s: Double) -> String {
        let t = max(0, Int(s.rounded()))
        return String(format: "%d:%02d", t / 60, t % 60)
    }

    static func day(_ key: String) -> String { key.isEmpty ? String(localized: "未知日期") : key.replacingOccurrences(of: "-", with: "/") }

    static func dateTime(_ iso: String?) -> String {
        guard let d = ISODate.parse(iso) else { return "—" }
        return shortDateTime(d)
    }

    /// `2026/07/30 14:51` — locale-independent, matches the day headers.
    static func shortDateTime(_ d: Date) -> String { shortFormatter.string(from: d) }
    private static let shortFormatter: DateFormatter = {
        let f = DateFormatter(); f.dateFormat = "yyyy/MM/dd HH:mm"; return f
    }()
}

/// Thin colored progress bar (system ProgressView ignores tint in inactive windows).
struct ProgressBar: View {
    let value: Double
    var color: Color = Theme.accent
    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(Theme.divider)
                Capsule().fill(color).frame(width: g.size.width * min(1, max(0, value)))
            }
        }
        .frame(height: 5)
    }
}

struct EmptyStateView: View {
    let icon: String
    let title: String
    var detail: String = ""
    var body: some View {
        VStack(spacing: 10) {
            Image(systemName: icon).font(.system(size: 40, weight: .light)).foregroundStyle(Theme.text3)
            Text(title).font(.system(size: 15, weight: .semibold)).foregroundStyle(Theme.text)
            if !detail.isEmpty {
                Text(detail).font(Theme.body).foregroundStyle(Theme.text2).multilineTextAlignment(.center).frame(maxWidth: 360)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}
