import AppKit
import AVKit
import Observation
import SwiftUI

/// Effects library state. Lives on AppState so a preview being made is not lost
/// while the user is on another tab.
@MainActor @Observable
final class EffectsModel {
    var effects: [EffectItem] = []
    var dir = ""
    /// The rough-cut director's switch for all effects.
    var allEnabled = true
    var loaded = false
    var loadError: String?
    /// Effect whose preview is on screen; one at a time.
    var playing: String?
    /// Effect whose preview is being made; one at a time.
    var making: String?
    /// Why a preview could not be made, by effect id.
    var problems: [String: String] = [:]

    func load(_ api: APIClient) async {
        do {
            let r = try await api.effects()
            (effects, dir, allEnabled, loadError) = (r.effects, r.dir, r.enabled, nil)
            loaded = true
        } catch { loadError = error.localizedDescription }
    }

    func setEnabled(_ id: String, _ on: Bool, _ api: APIClient) async throws {
        update(id) { $0.enabled = on }
        do { try await api.setEffect(id, enabled: on) } catch {
            update(id) { $0.enabled = !on }
            throw error
        }
    }

    func setSound(_ id: String, _ sound: String?, _ api: APIClient) async throws {
        try await api.setEffectSound(id, sound ?? "")
        update(id) { $0.sound = sound }
    }

    func makePreview(_ id: String, _ api: APIClient) async {
        guard making == nil else { return }
        making = id
        problems[id] = nil
        defer { making = nil }
        do {
            let made = try await api.makeEffectPreview(id)
            update(id) { ($0.preview, $0.poster) = (made.preview, made.poster) }
        } catch { problems[id] = error.localizedDescription }
    }

    private func update(_ id: String, _ change: (inout EffectItem) -> Void) {
        if let i = effects.firstIndex(where: { $0.id == id }) { change(&effects[i]) }
    }
}

/// Every effect a rough cut can use: what it looks like, when it is used, and a switch.
struct EffectsView: View {
    @Environment(AppState.self) private var app

    var body: some View {
        let m = app.effects
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("特效库").font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.text)
                if m.loaded {
                    Text("共 \(m.effects.count) 个，已启用 \(m.effects.count(where: \.enabled)) 个")
                        .font(Theme.caption).foregroundStyle(Theme.text3)
                }
                Spacer()
                Button { NSWorkspace.shared.open(URL(fileURLWithPath: m.dir, isDirectory: true)) } label: {
                    Label("在 Finder 中显示", systemImage: "folder")
                }
                .buttonStyle(.ghost).disabled(m.dir.isEmpty)
            }
            .padding(.horizontal, 20).frame(height: 56)
            Rectangle().fill(Theme.divider).frame(height: 1)
            if m.loaded, !m.allEnabled {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Theme.warning)
                    Text("「综艺特效」总开关已关闭，下面的特效都不会使用。").font(Theme.body).foregroundStyle(Theme.text)
                    Spacer()
                    Button("助手设置") { app.showCutSettings = true }.buttonStyle(.ghost)
                }
                .padding(.horizontal, 20).padding(.vertical, 10)
                .background(Theme.warning.opacity(0.08))
            }
            content(m)
        }
        .background(Theme.mainBG)
        .task(id: app.libraryPath) {
            guard app.libraryPath?.isEmpty == false else { return }
            await m.load(app.api)
            await app.sounds.load(app.api)
        }
        .onChange(of: app.showCutSettings) { _, open in if !open { Task { await m.load(app.api) } } }
        .onDisappear { m.playing = nil; app.sounds.player.stop() }
    }

    @ViewBuilder private func content(_ m: EffectsModel) -> some View {
        if app.libraryPath == "" {
            EmptyStateView(icon: "wand.and.stars", title: String(localized: "特效库"),
                           detail: String(localized: "请先在「素材库」中选择素材库文件夹。"))
        } else if m.loaded {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("粗剪会从这里挑选特效。关掉的特效不会再被选用，也不会发送到 Final Cut Pro；重新打开后，已有粗剪里的会恢复。")
                        .font(Theme.body).foregroundStyle(Theme.text2)
                        .fixedSize(horizontal: false, vertical: true)
                    grid(m.effects.filter { $0.single != true })
                    let singles = m.effects.filter { $0.single == true }
                    if !singles.isEmpty {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("单件").font(.system(size: 15, weight: .semibold)).foregroundStyle(Theme.text)
                            Text("上面特效里的一样东西，不带花字。粗剪不会用；在对话里点名才会加，比如「1:30 加个星星」。")
                                .font(Theme.body).foregroundStyle(Theme.text2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.top, 12)
                        grid(singles)
                    }
                }
                .padding(20)
            }
        } else if let e = m.loadError {
            EmptyStateView(icon: "exclamationmark.triangle", title: String(localized: "读取特效库失败"), detail: e)
        } else {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

private func grid(_ effects: [EffectItem]) -> some View {
    LazyVGrid(columns: [GridItem(.adaptive(minimum: 260), spacing: 14, alignment: .top)], spacing: 14) {
        ForEach(effects) { EffectCard(effect: $0) }
    }
}

private struct EffectCard: View {
    @Environment(AppState.self) private var app
    let effect: EffectItem
    @State private var hovering = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            picture
            info
        }
        .background(Theme.card)
        .clipShape(RoundedRectangle(cornerRadius: Theme.rMedium))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
        .onHover { hovering = $0 }
    }

    private var picture: some View {
        let m = app.effects
        return Color.clear
            .aspectRatio(16 / 9, contentMode: .fit)
            .overlay {
                if m.playing == effect.id, let path = effect.preview {
                    LoopingVideo(url: URL(fileURLWithPath: path))
                } else {
                    LocalImage(path: effect.poster, contentMode: .fit)
                }
            }
            .clipped()
            .opacity(effect.enabled ? 1 : 0.45)
            .overlay {
                if effect.preview != nil {
                    Button { m.playing = m.playing == effect.id ? nil : effect.id } label: {
                        ZStack {
                            Color.clear
                            if hovering || m.playing != effect.id {
                                Image(systemName: m.playing == effect.id ? "stop.fill" : "play.fill")
                                    .font(.system(size: 16, weight: .semibold)).foregroundStyle(.white)
                                    .frame(width: 42, height: 42)
                                    .background(Circle().fill(.black.opacity(0.55)))
                            }
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help(m.playing == effect.id ? "停止预览" : "播放预览")
                }
            }
            .overlay(alignment: .topLeading) { badge(EffectText.category(effect.category)).padding(6) }
            .overlay(alignment: .topTrailing) {
                if effect.source == "custom" { badge(String(localized: "自定义")).padding(6) }
            }
    }

    private func badge(_ s: String) -> some View {
        Text(s).font(.system(size: 10, weight: .semibold)).foregroundStyle(.white)
            .padding(.horizontal, 6).padding(.vertical, 2)
            .background(RoundedRectangle(cornerRadius: 4).fill(.black.opacity(0.55)))
    }

    private var info: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text(name).font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(effect.enabled ? Theme.text : Theme.text2)
                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                Toggle(name, isOn: Binding(get: { effect.enabled }, set: { on in
                    Task {
                        do { try await app.effects.setEnabled(effect.id, on, app.api) }
                        catch { app.report(error, String(localized: "保存特效开关失败")) }
                    }
                }))
                .toggleStyle(.switch).controlSize(.mini).labelsHidden()
                .help(effect.enabled ? "已启用，点击关闭" : "已关闭，点击启用")
            }
            row(String(localized: "使用场景"), effect.use_when.map { builtin ? EffectText.translated($0) : $0 }
                .joined(separator: String(localized: "、")))
            if !effect.keywords.isEmpty {
                row(String(localized: "常见台词"), effect.keywords.joined(separator: String(localized: "、")))
            }
            row(String(localized: "限制"), EffectText.limits(effect))
            if !app.sounds.sounds.isEmpty || effect.sound != nil { soundRow }
            if effect.preview == nil { missingPreview }
        }
        .padding(12)
    }

    /// Its own sounds, or one of the sound library.
    private var soundRow: some View {
        let sounds = app.sounds
        let chosen = sounds.sounds.first { $0.id == effect.sound }
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("声音").font(Theme.caption).foregroundStyle(Theme.text3).frame(width: 56, alignment: .leading)
            Menu(chosen?.name ?? String(localized: "自带的音效")) {
                Picker("声音", selection: Binding(get: { effect.sound ?? "" }, set: { choose($0) })) {
                    Text("自带的音效").tag("")
                    Divider()
                    ForEach(sounds.sounds.filter { $0.enabled || $0.id == effect.sound }) { Text(verbatim: $0.name).tag($0.id) }
                }
                .pickerStyle(.inline).labelsHidden()
            }
            .menuStyle(.borderlessButton).fixedSize().font(Theme.caption)
            .help("用音效库里的一个声音代替它自带的，只影响以后新加的；已有的项目不变")
            if let chosen {
                Button { sounds.player.toggle(chosen.id, chosen.file, gain: chosen.gain_db) } label: {
                    Image(systemName: sounds.player.playing == chosen.id ? "stop.fill" : "play.fill").font(.system(size: 10))
                }
                .buttonStyle(.plain).foregroundStyle(Theme.text2).help("试听")
            }
        }
    }

    private func choose(_ sound: String) {
        Task {
            do { try await app.effects.setSound(effect.id, sound.isEmpty ? nil : sound, app.api) }
            catch { app.report(error, String(localized: "换声音失败")) }
        }
    }

    private func row(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label).font(Theme.caption).foregroundStyle(Theme.text3)
                .frame(width: 56, alignment: .leading)
            Text(value).font(Theme.caption).foregroundStyle(Theme.text2)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var missingPreview: some View {
        let m = app.effects
        return VStack(alignment: .leading, spacing: 4) {
            if let problem = m.problems[effect.id] {
                Label(problem, systemImage: "exclamationmark.triangle.fill")
                    .font(Theme.caption).foregroundStyle(Theme.warning)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Button { Task { await m.makePreview(effect.id, app.api) } } label: {
                if m.making == effect.id {
                    HStack(spacing: 6) { ProgressView().controlSize(.mini); Text("正在制作预览…") }
                } else {
                    Label("制作预览", systemImage: "sparkles")
                }
            }
            .buttonStyle(.ghost).disabled(m.making != nil)
            .help("用素材库里的一条视频在本机渲染，原视频不会被修改")
        }
    }

    private var builtin: Bool { effect.source == "builtin" }
    private var name: String { builtin ? EffectText.translated(effect.name) : effect.name }
}

/// Wording for what the engine sends as ids, plus the built-in effects' own Chinese texts.
private enum EffectText {
    /// Built-in names and scenes are string catalog keys; without a translation they stay as they are.
    static func translated(_ s: String) -> String { Bundle.main.localizedString(forKey: s, value: s, table: nil) }

    static func category(_ id: String) -> String {
        switch id {
        case "head": String(localized: "头部")
        case "person": String(localized: "人物")
        case "caption": String(localized: "花字")
        case "camera": String(localized: "运镜")
        case "overlay": String(localized: "画面叠加")
        case "time": String(localized: "定格")
        default: id
        }
    }

    static func limits(_ e: EffectItem) -> String {
        let length = String(localized: "镜头至少 \(e.duration_s.formatted(.number.precision(.fractionLength(1)))) 秒")
        return ([length] + e.limits.map(limit)).joined(separator: String(localized: "；"))
    }

    private static func limit(_ id: String) -> String {
        switch id {
        case "face": String(localized: "要有清晰的人脸")
        case "person_mask": String(localized: "要能抠出人物")
        case "headroom": String(localized: "头顶要有空间")
        case "short_caption": String(localized: "花字最多 4 个字")
        case "caption_room": String(localized: "脸旁边要有放字的地方")
        case "scene": String(localized: "素材库里要有相关的 B-roll")
        case "sdr": String(localized: "不支持 HDR 素材")
        default: id
        }
    }
}

/// A short silent clip played over and over, without controls.
private struct LoopingVideo: NSViewRepresentable {
    let url: URL

    final class Coordinator { var looper: AVPlayerLooper? }
    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> AVPlayerView {
        let player = AVQueuePlayer()
        context.coordinator.looper = AVPlayerLooper(player: player, templateItem: AVPlayerItem(url: url))
        let view = AVPlayerView()
        view.controlsStyle = .none
        view.player = player
        player.play()
        return view
    }

    func updateNSView(_ view: AVPlayerView, context: Context) {}

    static func dismantleNSView(_ view: AVPlayerView, coordinator: Coordinator) { view.player?.pause() }
}
