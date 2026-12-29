import AppKit
import Observation
import SwiftUI

enum NavTab: Int, CaseIterable, Identifiable {
    case library = 1, jobs, cutplan, subtitles, logs, covers, effects, sounds
    var id: Int { rawValue }

    var title: String {
        switch self {
        case .library: String(localized: "素材库")
        case .jobs: String(localized: "任务队列")
        case .cutplan: String(localized: "剪辑助手")
        case .subtitles: String(localized: "字幕导出")
        case .logs: String(localized: "后端日志")
        case .covers: String(localized: "封面生成")
        case .effects: String(localized: "特效库")
        case .sounds: String(localized: "音效库")
        }
    }

    var icon: String {
        switch self {
        case .library: "square.grid.2x2"
        case .jobs: "list.bullet.rectangle"
        case .cutplan: "scissors"
        case .subtitles: "captions.bubble"
        case .logs: "text.alignleft"
        case .covers: "photo.on.rectangle.angled"
        case .effects: "wand.and.stars"
        case .sounds: "speaker.wave.2"
        }
    }
}

enum SortOrder: String, CaseIterable { case newest, oldest }

struct AppNotification: Identifiable, Equatable {
    enum Kind { case success, info, warning, error }
    let id = UUID()
    let kind: Kind
    let title: String
    var detail: String = ""
}

/// Client-side filters over the clip list (same semantics as the old web UI).
struct ClipFilter: Equatable {
    var day: String?
    var roll: RollType?
    var tag: String?
    var isActive: Bool { day != nil || roll != nil || tag != nil }
}

@Observable
final class AppState {
    let backend = BackendManager()

    var tab: NavTab = .library
    /// Bumped to ask RootView to open the Settings window (SwiftUI `openSettings`).
    var settingsRequest = 0
    let cut = CutplanModel()
    var showCutSettings = false
    var showMemory = false
    let subtitles = SubtitlesModel()
    let covers = CoversModel()
    let effects = EffectsModel()
    let sounds = SoundsModel()
    var toast: AppNotification? {
        didSet {
            guard let t = toast else { return }
            Task { try? await Task.sleep(for: .seconds(4)); if toast?.id == t.id { toast = nil } }
        }
    }

    // Library binding: nil = unknown (not loaded yet), "" = none bound.
    var libraryPath: String?

    // Clips + gallery state
    var clips: [ClipSummary] = []
    var clipsLoaded = false
    var searchText = ""
    var filter = ClipFilter()
    var sort: SortOrder = .newest
    var collapsedDays: Set<String> = []
    var selectedClipID: Int?
    var showFilters = true
    /// Bumped whenever a background job finishes, so the open inspector re-fetches.
    var detailRevision = 0

    // Jobs
    var jobs: [JobItem] = []
    var jobsPaused = false
    var scanning = false
    var confirmResumeBeforeScan = false
    @ObservationIgnored private var activeJobIDs: Set<Int> = []
    @ObservationIgnored private var pollTask: Task<Void, Never>?

    var api: APIClient { APIClient(baseURL: backend.baseURL) }

    var activeJob: JobItem? { jobs.first { $0.isActive && $0.kind != "subtitle" && $0.kind != "cover" } }

    // MARK: Lifecycle

    func start() {
        backend.launch()
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            var wasReady = false
            while !Task.isCancelled {
                guard let self else { return }
                let ready = self.backend.status.isReady
                if ready && !wasReady { await self.onBackendReady() }
                wasReady = ready
                if ready { await self.refreshJobs() }
                try? await Task.sleep(for: .seconds(2))
            }
        }
    }

    private func onBackendReady() async {
        await refreshLibrary()
        Task {
            switch await ModelServerProbe.check() {
            case .ready: break
            case .unreachable:
                notify(.warning, String(localized: "未检测到 AI 模型服务"), String(localized: "A-roll 简介与 B-roll 打标需要本机的 OpenAI 兼容服务（如 OMLX）。可在设置中配置地址。"))
            case .missingModels(let m):
                notify(.warning, String(localized: "AI 模型服务缺少模型"), m.joined(separator: "、"))
            }
        }
    }

    func notify(_ kind: AppNotification.Kind, _ title: String, _ detail: String = "") {
        withAnimation { toast = AppNotification(kind: kind, title: title, detail: detail) }
    }

    func report(_ error: Error, _ title: String = String(localized: "操作失败")) {
        notify(.error, title, error.localizedDescription)
    }

    // MARK: Library

    func refreshLibrary() async {
        do {
            libraryPath = try await api.library().library_path ?? ""
            if libraryPath?.isEmpty == false {
                await syncUILanguage()
                await refreshClips()
            } else { clips = []; clipsLoaded = true }
        } catch {
            report(error, String(localized: "读取素材库失败"))
        }
    }

    /// Tell the engine which language the UI is in (the director's replies follow it). Only
    /// sent when it changed: a settings PUT rebuilds the engine's pipeline.
    private func syncUILanguage() async {
        let code = AppLanguage.backendCode, key = "syncedUILanguage"
        guard UserDefaults.standard.string(forKey: key) != code else { return }
        if (try? await api.putSettings(["ui_language": code])) != nil {
            UserDefaults.standard.set(code, forKey: key)
        }
    }

    func refreshClips() async {
        do {
            clips = try await api.clips()
            if let id = selectedClipID, !clips.contains(where: { $0.id == id }) { selectedClipID = nil }
        } catch {
            report(error, String(localized: "读取素材失败"))
        }
        clipsLoaded = true
    }

    func bindLibrary(_ path: String) async {
        do {
            try await api.setLibrary(path)
            selectedClipID = nil
            filter = ClipFilter()
            await refreshLibrary()
            notify(.success, String(localized: "已切换素材库"), path)
        } catch {
            report(error, String(localized: "无法使用该素材库"))
        }
    }

    func chooseLibrary() {
        guard let u = Panels.chooseDirectory(title: String(localized: "选择素材库文件夹（整理后的副本与目录数据存放于此）")) else { return }
        Task { await bindLibrary(u.path) }
    }

    // MARK: Derived gallery data

    /// Search + filters + sort, applied client-side.
    var visibleClips: [ClipSummary] {
        let q = searchText.trimmingCharacters(in: .whitespaces).lowercased()
        let filtered = clips.filter { c in
            if !q.isEmpty {
                let hit = c.displayName.lowercased().contains(q)
                    || (c.summary?.lowercased().contains(q) ?? false)
                    || (c.description?.lowercased().contains(q) ?? false)
                    || c.tagNames.contains { $0.lowercased().contains(q) }
                if !hit { return false }
            }
            if let r = filter.roll, c.roll != r { return false }
            if let t = filter.tag, !c.tagNames.contains(t) { return false }
            if let d = filter.day, ISODate.dayKey(c.captureDate) != d { return false }
            return true
        }
        // Parse each date once (decorate-sort), not inside the comparator.
        let newest = sort == .newest
        return filtered.map { ($0, $0.captureDate ?? .distantPast) }
            .sorted { newest ? $0.1 > $1.1 : $0.1 < $1.1 }
            .map(\.0)
    }

    /// Visible clips grouped by local shooting day (order follows the sort).
    var dayGroups: [(day: String, clips: [ClipSummary])] {
        var order: [String] = []
        var map: [String: [ClipSummary]] = [:]
        for c in visibleClips {
            let k = ISODate.dayKey(c.captureDate) ?? ""
            if map[k] == nil { order.append(k) }
            map[k, default: []].append(c)
        }
        return order.map { ($0, map[$0]!) }
    }

    var selectedClip: ClipSummary? { clips.first { $0.id == selectedClipID } }

    // MARK: Actions

    func scan() {
        guard !scanning else { return }
        if jobsPaused { confirmResumeBeforeScan = true; return }
        Task { await runScan() }
    }

    func resumeAndScan() {
        Task {
            do { try await api.resumeAll() } catch { report(error); return }
            jobsPaused = false
            await runScan()
        }
    }

    private func runScan() async {
        scanning = true
        defer { scanning = false }
        do {
            let ref = try await api.scan()
            notify(.info, String(localized: "已开始扫描"), String(localized: "任务 #\(ref.job_id)：新素材会在处理完成后出现在素材库中。"))
            await refreshJobs()
        } catch {
            report(error, String(localized: "扫描失败"))
        }
    }

    func suggestAllKeyframes() {
        Task {
            do {
                let ref = try await api.suggestAllKeyframes()
                if ref.count == 0 { notify(.info, String(localized: "所有素材都已有关键帧建议")) }
                else { notify(.info, String(localized: "已开始生成关键帧"), String(localized: "共 \(ref.count ?? 0) 条素材")); await refreshJobs() }
            } catch { report(error) }
        }
    }

    func refreshJobs() async {
        guard let r = try? await api.jobs() else { return }
        jobs = r.jobs
        jobsPaused = r.paused
        let nowActive = Set(r.jobs.filter(\.isActive).map(\.id))
        // A job finished since the last poll → new/updated clips are in the catalog.
        if !activeJobIDs.subtracting(nowActive).isEmpty {
            await refreshClips()
            detailRevision += 1
        }
        activeJobIDs = nowActive
    }

    func togglePauseAll() {
        Task {
            do {
                if jobsPaused { try await api.resumeAll() } else { try await api.pauseAll() }
                await refreshJobs()
            } catch { report(error) }
        }
    }

    // MARK: Files (native — no round trip through the backend)

    func open(_ path: String) {
        let u = URL(fileURLWithPath: path)
        guard FileManager.default.fileExists(atPath: u.path) else {
            notify(.warning, String(localized: "文件不存在"), path); return
        }
        NSWorkspace.shared.open(u)
    }

    func reveal(_ path: String) {
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }
}
