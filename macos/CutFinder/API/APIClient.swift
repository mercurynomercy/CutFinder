import Foundation

nonisolated struct APIError: LocalizedError, Sendable {
    let message: String
    var status: Int = 0
    var errorDescription: String? { message }
}

/// Thin async client for the local FastAPI engine (`/api/*`).
nonisolated struct APIClient: Sendable {
    let baseURL: URL

    // MARK: Library / settings

    func library() async throws -> LibraryResponse { try await get("library") }
    func setLibrary(_ path: String) async throws { try await send("POST", "library", body: ["path": path]) }
    func settings() async throws -> SettingsResponse { try await get("settings") }
    func putSettings(_ body: [String: Any]) async throws { try await send("PUT", "settings", body: body) }
    func testConnection(_ body: [String: Any]) async throws -> ConnectionTestResult {
        try await decode(send("POST", "settings/openai/test", body: body))
    }
    func modelsStatus(dir: String, whisper: String, qwenASR: String, qwenAligner: String) async throws -> ModelsStatus {
        try await get("models/status", query: [
            URLQueryItem(name: "dir", value: dir), URLQueryItem(name: "whisper", value: whisper),
            URLQueryItem(name: "qwen_asr", value: qwenASR), URLQueryItem(name: "qwen_aligner", value: qwenAligner),
        ])
    }
    func orphans() async throws -> OrphansResponse { try await get("library/orphans") }
    func deleteOrphans(_ ids: [Int]) async throws -> DeleteOrphansResponse {
        try await decode(send("POST", "library/orphans/delete", body: ["clip_ids": ids]))
    }

    // MARK: Clips

    func clips() async throws -> [ClipSummary] { try await get("clips") }
    func clip(_ id: Int) async throws -> ClipDetail { try await get("clips/\(id)") }
    func correctRoll(_ id: Int, _ roll: RollType) async throws -> RollCorrection {
        try await decode(send("PATCH", "clips/\(id)/roll", query: [URLQueryItem(name: "roll", value: roll.rawValue)]))
    }
    func editClip(_ id: Int, summary: String? = nil, description: String? = nil) async throws {
        var body: [String: Any] = [:]
        if let summary { body["summary"] = summary }
        if let description { body["description"] = description }
        try await send("PATCH", "clips/\(id)", body: body)
    }
    func setTags(_ id: Int, _ tags: [TagItem]) async throws {
        try await send("PUT", "clips/\(id)/tags", body: ["tags": tags.map { ["name": $0.name, "source": $0.source] }])
    }
    func reanalyze(_ id: Int) async throws -> JobRef { try await decode(send("POST", "clips/\(id)/reanalyze")) }
    func suggestKeyframes(_ id: Int) async throws -> JobRef { try await decode(send("POST", "clips/\(id)/keyframes")) }
    func suggestAllKeyframes() async throws -> JobRef { try await decode(send("POST", "keyframes")) }
    func keyframeImageURL(_ id: Int, rank: Int) -> URL { url("clips/\(id)/keyframes/\(rank)/image") }

    // MARK: Jobs / logs

    func scan() async throws -> JobRef { try await decode(send("POST", "scan")) }
    func jobs() async throws -> JobsResponse { try await get("jobs") }
    func job(_ id: Int) async throws -> JobItem { try await get("jobs/\(id)") }
    func deleteJob(_ id: Int) async throws { try await send("DELETE", "jobs/\(id)") }
    func retryJob(_ id: Int) async throws { try await send("POST", "jobs/\(id)/retry") }
    func resumeJob(_ id: Int) async throws { try await send("POST", "jobs/\(id)/resume") }
    func pauseAll() async throws { try await send("POST", "jobs/pause") }
    func resumeAll() async throws { try await send("POST", "jobs/resume") }
    func logs(after: Int) async throws -> LogsResponse {
        try await get("logs", query: [URLQueryItem(name: "after", value: String(after))])
    }

    // MARK: Rough cut

    func cutSessions() async throws -> [CutSession] { (try await get("cut/sessions") as CutSessionsResponse).sessions }
    /// `eventsAfter`: only trace events newer than this id (0 = all).
    func cutSession(_ id: Int, eventsAfter: Int = 0) async throws -> CutSessionDetail {
        try await get("cut/sessions/\(id)", query: eventsAfter > 0 ? [URLQueryItem(name: "events_after", value: "\(eventsAfter)")] : [])
    }
    func createCutSession(title: String) async throws -> CutSession {
        try await decode(send("POST", "cut/sessions", body: ["title": title]))
    }
    func deleteCutSession(_ id: Int) async throws { try await send("DELETE", "cut/sessions/\(id)") }
    func sendCutMessage(_ id: Int, text: String, pictures: [Data] = []) async throws {
        try await send("POST", "cut/sessions/\(id)/messages",
                       body: ["text": text, "images": pictures.map { $0.base64EncodedString() }])
    }
    func setCutTarget(_ id: Int, _ target: CutTarget) async throws {
        try await send("PUT", "cut/sessions/\(id)/target",
                       body: ["library": target.library, "event": target.event, "project": target.project])
    }
    /// Adds the rough cut to the session's library as a new project; waits for Final Cut Pro.
    func sendCut(_ id: Int) async throws -> SentCut {
        try await decode(send("POST", "cut/sessions/\(id)/send", timeout: 600))
    }
    /// The narration the rough cut left out, by day.
    func unusedClips(_ id: Int) async throws -> [UnusedDay] {
        (try await get("cut/sessions/\(id)/unused") as UnusedResponse).days
    }
    /// Has the missing reasons written; the session runs meanwhile.
    func writeReasons(_ id: Int) async throws { try await send("POST", "cut/sessions/\(id)/unused/reasons") }
    /// Has the places of the clips added back listed for the current Final Cut Pro project.
    func insertAdded(_ id: Int) async throws { try await send("POST", "cut/sessions/\(id)/added/insert") }
    func setAddedBack(_ id: Int, clip: Int, _ on: Bool) async throws -> CutPlan {
        (try await decode(send(on ? "PUT" : "DELETE", "cut/sessions/\(id)/added/\(clip)")) as PlanResponse).plan
    }
    /// Makes a short video of one of the cuts waiting to be confirmed.
    func previewCut(_ id: Int, _ number: Int) async throws -> URL {
        struct Made: Codable { var path: String }
        let made: Made = try await decode(send("POST", "cut/sessions/\(id)/cuts/\(number)/preview", timeout: 120))
        return URL(fileURLWithPath: made.path)
    }
    /// The events and projects of a Final Cut Pro library; large ones take a while.
    func finalCutProjects(library: String) async throws -> FinalCutLibrary {
        try await decode(send("POST", "fcp/projects", body: ["library": library], timeout: 600))
    }

    func memory() async throws -> [MemoryEntry] { (try await get("assist/memory") as MemoryResponse).entries }
    func addMemory(_ text: String) async throws -> MemoryEntry {
        try await decode(send("POST", "assist/memory", body: ["text": text]))
    }
    func changeMemory(_ id: Int, text: String) async throws { try await send("PUT", "assist/memory/\(id)", body: ["text": text]) }
    func deleteMemory(_ id: Int) async throws { try await send("DELETE", "assist/memory/\(id)") }

    // MARK: Effects library

    func effects() async throws -> EffectsResponse { try await get("effects") }
    func setEffect(_ id: String, enabled: Bool) async throws { try await send("PUT", "effects/\(id)", body: ["enabled": enabled]) }
    /// `""` for the effect's own sounds.
    func setEffectSound(_ id: String, _ sound: String) async throws { try await send("PUT", "effects/\(id)/sound", body: ["sound": sound]) }
    /// Tries several clips, so it may take minutes.
    func makeEffectPreview(_ id: String) async throws -> EffectItem {
        try await decode(send("POST", "effects/\(id)/preview", timeout: 600))
    }

    // MARK: Sound library

    func sounds() async throws -> SoundsResponse { try await get("sounds") }
    func addSound(_ path: String) async throws -> SoundItem {
        try await decode(send("POST", "sounds", body: ["path": path], timeout: 120))
    }
    /// Cuts a file with several sounds; they wait until `keepSounds`.
    func splitSounds(_ path: String) async throws -> [SoundPiece] {
        struct Cut: Codable { var pieces: [SoundPiece] }
        let cut: Cut = try await decode(send("POST", "sounds/split", body: ["path": path], timeout: 600))
        return cut.pieces
    }
    /// Adds the waiting sounds named here (key → name) and drops the others.
    func keepSounds(_ names: [String: String]) async throws { try await send("POST", "sounds/keep", body: ["names": names]) }
    func changeSound(_ id: String, _ body: [String: Any]) async throws -> SoundItem {
        try await decode(send("PUT", "sounds/\(id)", body: body))
    }
    func deleteSound(_ id: String) async throws { try await send("DELETE", "sounds/\(id)") }

    // MARK: Subtitles

    func exportSubtitles(video: String, outDir: String, formats: [String]) async throws -> JobRef {
        try await decode(send("POST", "subtitles/export", body: ["video_path": video, "out_dir": outDir, "formats": formats]))
    }
    func subtitleModelReady() async throws -> Bool { (try await get("subtitles/model-ready") as ModelReady).ready }
    func subtitleResult(_ jobID: Int) async throws -> SubtitleResult { try await get("subtitles/\(jobID)") }

    // MARK: Covers

    func generateCovers(video: String, count: Int, title: String, subtitle: String, titleTokens: Int, fresh: Bool) async throws -> JobRef {
        try await decode(send("POST", "covers", body: ["video_path": video, "count": count, "title": title, "subtitle": subtitle, "title_tokens": titleTokens, "fresh": fresh]))
    }
    func coverResult(_ jobID: Int) async throws -> CoverResult { try await get("covers/\(jobID)") }
    func exportCovers(_ jobID: Int, outDir: String, indexes: [Int]?, platforms: [String]) async throws -> [String] {
        var body: [String: Any] = ["out_dir": outDir, "platforms": platforms]
        if let indexes { body["indexes"] = indexes }
        return (try await decode(send("POST", "covers/\(jobID)/export", body: body)) as CoverExport).files
    }

    /// Absolute URL for a backend-relative path such as `/api/clips/3/thumbnail`.
    func absolute(_ path: String) -> URL { URL(string: path, relativeTo: baseURL)?.absoluteURL ?? baseURL }

    /// Poll a job until it reaches a terminal state (or the timeout elapses).
    func waitForJob(_ id: Int, timeout: TimeInterval = 30 * 60) async {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline, !Task.isCancelled {
            try? await Task.sleep(for: .seconds(1.5))
            if let j = try? await job(id), j.isTerminal { return }
        }
    }

    // MARK: Plumbing

    private func url(_ path: String, query: [URLQueryItem] = []) -> URL {
        var c = URLComponents(url: baseURL.appendingPathComponent("api/" + path), resolvingAgainstBaseURL: false)!
        if !query.isEmpty { c.queryItems = query }
        return c.url!
    }

    private func get<T: Decodable>(_ path: String, query: [URLQueryItem] = []) async throws -> T {
        try decode(try await send("GET", path, query: query))
    }

    private func decode<T: Decodable>(_ data: Data) throws -> T {
        do { return try JSONDecoder().decode(T.self, from: data) } catch {
            throw APIError(message: String(localized: "无法解析服务响应：\(error.localizedDescription)"))
        }
    }

    @discardableResult
    private func send(_ method: String, _ path: String, query: [URLQueryItem] = [], body: [String: Any]? = nil,
                      timeout: TimeInterval = 60) async throws -> Data {
        var req = URLRequest(url: url(path, query: query), timeoutInterval: method == "POST" && path == "scan" ? 600 : timeout)
        req.httpMethod = method
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, resp): (Data, URLResponse)
        do { (data, resp) = try await URLSession.shared.data(for: req) } catch {
            throw APIError(message: String(localized: "无法连接本地服务：\(error.localizedDescription)"))
        }
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            var msg = String(localized: "请求失败（HTTP \(code)）")
            if let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any], let d = o["detail"] {
                msg = (d as? String) ?? "\(d)"
            }
            throw APIError(message: msg, status: code)
        }
        return data
    }
}
