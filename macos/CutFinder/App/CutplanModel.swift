import Foundation
import Observation

/// Rough-cut director state (§3.15). Lives on AppState so a running turn keeps
/// polling while the user is on another tab.
@MainActor @Observable
final class CutplanModel {
    var sessions: [CutSession] = []
    var activeID: Int?
    var messages: [CutMessage] = []
    var plan: CutPlan?
    var busy = false
    /// Distinct director steps seen while polling (the "trajectory").
    var progressLog: [String] = []
    var progressOpen = false
    var pending: CutPending?
    var dayIndex: Int?
    var dayTotal: Int?
    var startedAt: Date?
    var loaded = false

    private static let activeKey = "cutfinder.cut-active-session"
    private var pollToken = 0

    var dayFraction: Double? {
        guard let i = dayIndex, let n = dayTotal, n > 0 else { return nil }
        return Double(i) / Double(n)
    }

    // MARK: Loading

    func load(_ api: APIClient) async {
        guard !loaded else { return }
        loaded = true
        await refreshSessions(api)
        guard !sessions.isEmpty else { return }
        let saved = UserDefaults.standard.object(forKey: Self.activeKey) as? Int
        await open(sessions.first { $0.id == saved }?.id ?? sessions[0].id, api)
    }

    func refreshSessions(_ api: APIClient) async {
        if let s = try? await api.cutSessions() { sessions = s }
    }

    func open(_ id: Int, _ api: APIClient) async {
        pollToken += 1
        let token = pollToken
        activeID = id
        UserDefaults.standard.set(id, forKey: Self.activeKey)
        messages = []; plan = nil; busy = false; progressLog = []; pending = nil
        dayIndex = nil; dayTotal = nil; startedAt = nil
        guard let d = try? await api.cutSession(id), token == pollToken else { return }
        messages = d.messages
        plan = d.plan
        pending = d.session.status == "waiting_for_input" ? d.session.pending : nil
        if d.session.status == "running" {
            push(d.session.progress)
            busy = true; progressOpen = true; startedAt = Date()
            await poll(id, token, api)
        }
    }

    func newSession(_ api: APIClient) async {
        guard let s = try? await api.createCutSession(title: "") else { return }
        await refreshSessions(api)
        await open(s.id, api)
    }

    func delete(_ id: Int, _ api: APIClient) async throws {
        try await api.deleteCutSession(id)
        await refreshSessions(api)
        if activeID == id {
            pollToken += 1
            activeID = nil; messages = []; plan = nil; busy = false; progressLog = []; pending = nil
            UserDefaults.standard.removeObject(forKey: Self.activeKey)
            if let first = sessions.first { await open(first.id, api) }
        }
    }

    // MARK: Turns

    func send(_ raw: String, _ api: APIClient) async throws {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !busy else { return }
        var id = activeID
        if id == nil {
            let s = try await api.createCutSession(title: String(text.prefix(24)))
            id = s.id
            activeID = s.id
            UserDefaults.standard.set(s.id, forKey: Self.activeKey)
            await refreshSessions(api)
        }
        guard let id else { return }
        pollToken += 1
        let token = pollToken
        messages.append(CutMessage(role: "user", content: text))
        pending = nil; busy = true; progressLog = []; dayIndex = nil; dayTotal = nil
        progressOpen = true; startedAt = Date()
        do { try await api.sendCutMessage(id, text: text) } catch {
            busy = false; startedAt = nil
            throw error
        }
        await poll(id, token, api)
        await refreshSessions(api)
    }

    /// Stop following the running turn. The backend has no cancel endpoint, so
    /// the turn keeps running there; reopening the session reattaches.
    func detach() {
        pollToken += 1
        busy = false; progressLog = []; dayIndex = nil; dayTotal = nil; pending = nil; startedAt = nil
    }

    private func poll(_ id: Int, _ token: Int, _ api: APIClient) async {
        let deadline = Date().addingTimeInterval(60 * 60)
        while Date() < deadline {
            guard token == pollToken else { return }
            if let d = try? await api.cutSession(id) {
                guard token == pollToken else { return }
                if let p = d.plan { plan = p }
                push(d.session.progress)
                dayIndex = d.session.day_index; dayTotal = d.session.day_total
                if d.session.status != "running" {
                    messages = d.messages
                    plan = d.plan
                    pending = d.session.pending
                    finish()
                    return
                }
            }
            try? await Task.sleep(for: .seconds(1.5))
        }
        if token == pollToken, let d = try? await api.cutSession(id) {
            messages = d.messages
            if let p = d.plan { plan = p }
        }
        finish()
    }

    private func finish() {
        busy = false; progressOpen = false; dayIndex = nil; dayTotal = nil; startedAt = nil
    }

    private func push(_ p: String?) {
        guard let p, !p.isEmpty, progressLog.last != p else { return }
        progressLog.append(p)
    }
}
