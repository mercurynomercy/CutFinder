import AppKit
import AVKit
import Observation
import SwiftUI

/// Sound library state. Lives on AppState so an import is not lost while the user is on another tab.
@MainActor @Observable
final class SoundsModel {
    enum Kind: String, CaseIterable { case all, sound, card, reaction }

    var sounds: [SoundItem] = []
    var dir = ""
    var loaded = false
    var loadError: String?
    var search = ""
    var kind = Kind.all
    /// File being added or cut up, for the progress line.
    var importing: String?
    /// Files that could not be added, with the reason.
    var problems: [String] = []
    /// Sounds cut out of a collection, waiting for the user.
    var pieces: [SoundPiece] = []
    var showPieces = false
    var editing: SoundItem?
    let player = SoundPlayer()

    var visible: [SoundItem] {
        let q = search.trimmingCharacters(in: .whitespaces).lowercased()
        return sounds.filter { s in
            (kind == .all || s.kind == kind.rawValue)
                && (q.isEmpty || ([s.name] + s.aliases + s.scenes).contains { $0.lowercased().contains(q) })
        }
    }

    func load(_ api: APIClient) async {
        do {
            let r = try await api.sounds()
            (sounds, dir, loadError) = (r.sounds, r.dir, nil)
            loaded = true
        } catch { loadError = error.localizedDescription }
    }

    func add(_ files: [URL], _ api: APIClient) async {
        guard importing == nil else { return }
        problems = []
        defer { importing = nil }
        for file in files {
            importing = file.lastPathComponent
            do { _ = try await api.addSound(file.path) } catch {
                problems.append("\(file.lastPathComponent): \(error.localizedDescription)")
            }
        }
        await load(api)
    }

    func split(_ file: URL, _ api: APIClient) async {
        guard importing == nil else { return }
        problems = []
        importing = file.lastPathComponent
        defer { importing = nil }
        do {
            pieces = try await api.splitSounds(file.path)
            showPieces = true
        } catch { problems = ["\(file.lastPathComponent): \(error.localizedDescription)"] }
    }

    func setEnabled(_ sound: SoundItem, _ on: Bool, _ api: APIClient) async throws {
        replace(try await api.changeSound(sound.id, ["enabled": on]))
    }

    func replace(_ sound: SoundItem) {
        if let i = sounds.firstIndex(where: { $0.id == sound.id }) { sounds[i] = sound }
    }
}

/// Plays one sound at a time, evened out the way it will be in a project.
@MainActor @Observable
final class SoundPlayer {
    private(set) var playing: String?
    @ObservationIgnored private var player: AVAudioPlayer?
    @ObservationIgnored private var ending: Task<Void, Never>?

    func toggle(_ id: String, _ path: String, gain: Double = 0) {
        let again = playing == id
        stop()
        guard !again, let p = try? AVAudioPlayer(contentsOf: URL(fileURLWithPath: path)) else { return }
        p.volume = Float(min(1, pow(10, gain / 20)))
        p.play()
        (player, playing) = (p, id)
        ending = Task { [weak self] in
            try? await Task.sleep(for: .seconds(p.duration + 0.1))
            if !Task.isCancelled { self?.playing = nil }
        }
    }

    func stop() {
        ending?.cancel()
        player?.stop()
        (player, playing) = (nil, nil)
    }
}

/// The user's own sounds: listen, name, switch, and add more.
struct SoundsView: View {
    @Environment(AppState.self) private var app
    @State private var dropping = false

    var body: some View {
        @Bindable var m = app.sounds
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("音效库").font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.text)
                if m.loaded {
                    Text("共 \(m.sounds.count) 个，已启用 \(m.sounds.count(where: \.enabled)) 个")
                        .font(Theme.caption).foregroundStyle(Theme.text3)
                }
                Spacer()
                Button { NSWorkspace.shared.open(URL(fileURLWithPath: m.dir, isDirectory: true)) } label: {
                    Label("在 Finder 中显示", systemImage: "folder")
                }
                .buttonStyle(.ghost).disabled(m.sounds.isEmpty)
                Button { if let file = Panels.chooseMedia(many: false).first { Task { await m.split(file, app.api) } } } label: {
                    Label("导入合集", systemImage: "scissors")
                }
                .buttonStyle(.ghost).disabled(m.importing != nil || !m.loaded)
                .help("一个文件里连着好几个声音：自动切开，听过再入库")
                Button { add(Panels.chooseMedia(many: true)) } label: { Label("添加音效", systemImage: "plus") }
                    .buttonStyle(.primary).disabled(m.importing != nil || !m.loaded)
            }
            .padding(.horizontal, 20).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            status(m)
            content(m)
        }
        .background(dropping ? Theme.accentLight : Theme.mainBG)
        .dropDestination(for: URL.self) { files, _ in
            guard m.loaded, m.importing == nil else { return false }
            add(files.filter(\.isFileURL))
            return true
        } isTargeted: { dropping = $0 }
        .task(id: app.libraryPath) { if app.libraryPath?.isEmpty == false { await m.load(app.api) } }
        .onDisappear { m.player.stop() }
        .sheet(isPresented: $m.showPieces) { PiecesSheet() }
        .sheet(item: $m.editing) { SoundEditor(sound: $0) }
    }

    private func add(_ files: [URL]) {
        if !files.isEmpty { Task { await app.sounds.add(files, app.api) } }
    }

    @ViewBuilder private func status(_ m: SoundsModel) -> some View {
        if let name = m.importing {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("正在处理 \(name)…").font(Theme.body).foregroundStyle(Theme.text2)
                Spacer()
            }
            .padding(.horizontal, 20).padding(.vertical, 10)
        } else if !m.problems.isEmpty {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Theme.warning)
                VStack(alignment: .leading, spacing: 4) {
                    Text("这些文件没有加进来：").font(Theme.body).foregroundStyle(Theme.text)
                    ForEach(m.problems, id: \.self) { Text($0).font(Theme.caption).foregroundStyle(Theme.text2) }
                }
                Spacer()
                IconButton(icon: "xmark", help: String(localized: "关闭")) { m.problems = [] }
            }
            .padding(.horizontal, 20).padding(.vertical, 10)
            .background(Theme.warning.opacity(0.08))
        }
    }

    @ViewBuilder private func content(_ m: SoundsModel) -> some View {
        @Bindable var m = m
        if app.libraryPath == "" {
            EmptyStateView(icon: "speaker.wave.2", title: String(localized: "音效库"),
                           detail: String(localized: "请先在「素材库」中选择素材库文件夹。"))
        } else if m.loaded, m.sounds.isEmpty {
            EmptyStateView(icon: "speaker.wave.2", title: String(localized: "还没有音效"),
                           detail: String(localized: "把音频或短视频拖进来。文件会复制一份存在这台 Mac 上，原文件不会改动。"))
        } else if m.loaded {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    HStack(spacing: 12) {
                        SearchField(text: $m.search, placeholder: String(localized: "搜索名字或场景")).frame(width: 240)
                        PillSegmented(items: SoundsModel.Kind.allCases.map { ($0, SoundText.kind($0.rawValue)) }, selection: $m.kind)
                            .frame(width: 320)
                        Spacer()
                    }
                    grid(m.visible.filter { $0.picture != nil })
                    grid(m.visible.filter { $0.picture == nil })
                }
                .padding(20)
            }
        } else if let e = m.loadError {
            EmptyStateView(icon: "exclamationmark.triangle", title: String(localized: "读取音效库失败"), detail: e)
        } else {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

@ViewBuilder private func grid(_ sounds: [SoundItem]) -> some View {
    if !sounds.isEmpty {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 220), spacing: 12, alignment: .top)], spacing: 12) {
            ForEach(sounds) { SoundCard(sound: $0) }
        }
    }
}

private struct SoundCard: View {
    @Environment(AppState.self) private var app
    let sound: SoundItem

    var body: some View {
        let m = app.sounds
        VStack(alignment: .leading, spacing: 0) {
            if let picture = sound.picture {
                ZStack {
                    if m.player.playing == sound.id { SilentVideo(url: URL(fileURLWithPath: picture)) }
                    else { LocalImage(path: sound.poster, contentMode: .fit) }
                }
                .aspectRatio(16 / 9, contentMode: .fit)
                .frame(maxWidth: .infinity).background(Theme.thumbBG).clipped()
            }
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    PlayButton(id: sound.id, path: sound.file, gain: sound.gain_db)
                    Text(sound.name).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                        .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Toggle(sound.name, isOn: Binding(get: { sound.enabled }, set: { on in
                        Task {
                            do { try await m.setEnabled(sound, on, app.api) }
                            catch { app.report(error, String(localized: "保存音效失败")) }
                        }
                    }))
                    .toggleStyle(.switch).controlSize(.mini).labelsHidden()
                    .help(sound.enabled ? "已启用，点击关闭" : "已关闭，点击启用")
                }
                HStack(spacing: 6) {
                    Text(verbatim: "\(SoundText.kind(sound.kind)) · \(SoundText.length(sound.duration_s))")
                        .font(Theme.caption).foregroundStyle(Theme.text3)
                    Spacer(minLength: 0)
                    IconButton(icon: "pencil", help: String(localized: "修改"), size: 22) { m.editing = sound }
                }
                if !sound.scenes.isEmpty {
                    Text(sound.scenes.joined(separator: String(localized: "、")))
                        .font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(2)
                }
            }
            .padding(10)
        }
        .opacity(sound.enabled ? 1 : 0.5)
        .background(Theme.card)
        .clipShape(RoundedRectangle(cornerRadius: Theme.rMedium))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
    }
}

private struct PlayButton: View {
    @Environment(AppState.self) private var app
    let id: String
    let path: String
    var gain = 0.0

    var body: some View {
        let player = app.sounds.player
        Button { player.toggle(id, path, gain: gain) } label: {
            Image(systemName: player.playing == id ? "stop.fill" : "play.fill")
                .font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.accent)
                .frame(width: 28, height: 28).background(Circle().fill(Theme.accentLight))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(player.playing == id ? "停止" : "试听")
    }
}

/// Name, other names, scenes, how a picture is used, and deleting.
private struct SoundEditor: View {
    @Environment(AppState.self) private var app
    @Environment(\.dismiss) private var dismiss
    let sound: SoundItem
    @State private var name: String
    @State private var aliases: String
    @State private var scenes: String
    @State private var kind: String
    @State private var confirmDelete = false

    init(sound: SoundItem) {
        self.sound = sound
        _name = State(initialValue: sound.name)
        _aliases = State(initialValue: sound.aliases.joined(separator: "、"))
        _scenes = State(initialValue: sound.scenes.joined(separator: "、"))
        _kind = State(initialValue: sound.kind)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("修改音效").font(Theme.title)
            field(String(localized: "名字"), $name)
            field(String(localized: "也可以叫"), $aliases, String(localized: "用顿号或逗号隔开"))
            field(String(localized: "使用场景"), $scenes, String(localized: "例如：尴尬、冷场"))
            if sound.picture != nil {
                Picker("画面", selection: $kind) {
                    Text("插在两段之间（字卡）").tag("card")
                    Text("盖住原画面（反应画面）").tag("reaction")
                }
                .pickerStyle(.radioGroup)
            }
            Text("来自 \(sound.origin)").font(Theme.caption).foregroundStyle(Theme.text3)
            HStack {
                Button("删除", role: .destructive) { confirmDelete = true }
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("保存") { save() }.buttonStyle(.primary).keyboardShortcut(.defaultAction)
                    .disabled(name.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(20).frame(width: 440)
        .confirmationDialog("删除「\(sound.name)」？", isPresented: $confirmDelete) {
            Button("删除", role: .destructive) { delete() }
        } message: { Text("只删除音效库里的副本，原文件不会改动。") }
    }

    private func field(_ label: String, _ text: Binding<String>, _ hint: String = "") -> some View {
        VStack(alignment: .leading, spacing: 4) {
            FieldLabel(title: label)
            TextField(hint, text: text).textFieldStyle(.roundedBorder)
        }
    }

    private func save() {
        var body: [String: Any] = ["name": name.trimmingCharacters(in: .whitespaces),
                                   "aliases": SoundText.list(aliases), "scenes": SoundText.list(scenes)]
        if kind != sound.kind { body["kind"] = kind }
        Task {
            do {
                app.sounds.replace(try await app.api.changeSound(sound.id, body))
                dismiss()
            } catch { app.report(error, String(localized: "保存音效失败")) }
        }
    }

    private func delete() {
        Task {
            do {
                try await app.api.deleteSound(sound.id)
                app.sounds.sounds.removeAll { $0.id == sound.id }
            } catch { app.report(error, String(localized: "没有删除")) }
            dismiss()
        }
    }
}

/// What was cut out of a collection: listen, rename, untick what is not wanted.
private struct PiecesSheet: View {
    @Environment(AppState.self) private var app
    @Environment(\.dismiss) private var dismiss
    @State private var names: [String: String] = [:]
    @State private var wanted: Set<String> = []
    @State private var saving = false

    var body: some View {
        let m = app.sounds
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("切出 \(m.pieces.count) 个声音").font(Theme.title)
                Spacer()
                Button(wanted.isEmpty ? "全选" : "全不选") { wanted = wanted.isEmpty ? Set(m.pieces.map(\.key)) : [] }
                    .buttonStyle(.ghost)
            }
            .padding(.horizontal, 20).frame(height: 52)
            Divider()
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 4) {
                    Text("先听一听，名字可以直接改；没有勾选的不会入库。").font(Theme.caption).foregroundStyle(Theme.text3)
                    ForEach(m.pieces) { row($0) }
                }
                .padding(20)
            }
            Divider()
            HStack {
                if saving { ProgressView().controlSize(.small) }
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("入库 \(wanted.count) 个") { keep() }.buttonStyle(.primary).disabled(wanted.isEmpty || saving)
            }
            .padding(14)
        }
        .frame(width: 600, height: 620)
        .onAppear {
            names = Dictionary(uniqueKeysWithValues: m.pieces.map { ($0.key, $0.name) })
            wanted = Set(m.pieces.filter(\.known.isEmpty).map(\.key))
        }
        .onDisappear { m.player.stop() }
    }

    private func row(_ piece: SoundPiece) -> some View {
        HStack(spacing: 10) {
            Toggle(piece.name, isOn: Binding(get: { wanted.contains(piece.key) }, set: { on in
                if on { wanted.insert(piece.key) } else { wanted.remove(piece.key) }
            }))
            .toggleStyle(.checkbox).labelsHidden()
            PlayButton(id: piece.key, path: piece.file)
            TextField("", text: Binding(get: { names[piece.key] ?? piece.name }, set: { names[piece.key] = $0 }))
                .textFieldStyle(.plain).font(Theme.body)
            if !piece.known.isEmpty {
                Text("库里已有：\(piece.known)").font(Theme.caption).foregroundStyle(Theme.warning).lineLimit(1)
            }
            Text(SoundText.length(piece.duration_s)).font(Theme.caption).foregroundStyle(Theme.text3).monospacedDigit()
        }
        .padding(.horizontal, 10).padding(.vertical, 4)
        .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
    }

    private func keep() {
        saving = true
        Task {
            defer { saving = false }
            do {
                try await app.api.keepSounds(names.filter { wanted.contains($0.key) })
                await app.sounds.load(app.api)
                dismiss()
            } catch { app.report(error, String(localized: "保存音效失败")) }
        }
    }
}

private enum SoundText {
    static func kind(_ id: String) -> String {
        switch id {
        case "all": String(localized: "全部")
        case "card": String(localized: "字卡")
        case "reaction": String(localized: "反应画面")
        default: String(localized: "声音")
        }
    }

    static func length(_ seconds: Double) -> String {
        String(localized: "\(seconds.formatted(.number.precision(.fractionLength(1)))) 秒")
    }

    static func list(_ text: String) -> [String] {
        text.split(whereSeparator: { "、,，;；\n".contains($0) }).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
}

/// The picture of a sound while the sound itself plays.
private struct SilentVideo: NSViewRepresentable {
    let url: URL

    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.controlsStyle = .none
        view.player = AVPlayer(url: url)
        view.player?.isMuted = true
        view.player?.play()
        return view
    }

    func updateNSView(_ view: AVPlayerView, context: Context) {}

    static func dismantleNSView(_ view: AVPlayerView, coordinator: ()) { view.player?.pause() }
}
