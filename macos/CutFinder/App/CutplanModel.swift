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
    /// The session's persisted generation trace, every turn, oldest first.
    var events: [CutEvent] = []
    /// Turns whose trace card is expanded. The running turn opens itself and
    /// closes when it finishes; the user can toggle any turn.
    var openTraces: Set<Int> = []
    /// Phases (`"<turn>/<phase id>"`) the user expanded or collapsed by hand;
    /// absent → the phase's default.
    var phaseToggles: [String: Bool] = [:]
    var pending: CutPending?
    /// The effects on the shot list, and the shots they were numbered for.
    private var placedEffects: (items: [CutEffectItem], shots: [CutShot]) = ([], [])
    /// Effect whose preview is open.
    var openEffect: String?
    var dayIndex: Int?
    var dayTotal: Int?
    var loaded = false
    /// nil → follow the window width (shown when wide); set by the user's toggle.
    var showSessions: Bool?
    var showNotes: Bool?
    /// A shooting date the shot list should scroll to (set by the notes panel).
    var scrollToDay: String?

    private static let activeKey = "cutfinder.cut-active-session"
    private var pollToken = 0
    /// Bumped when a message to a running turn starts and ends its request
    /// (odd = in flight). A poll overlapping one may predate the stored message,
    /// so it must not replace the messages or end the turn.
    private var sends = 0

    /// Empty while a running turn shows newer shots than the effects were placed on.
    var effects: [CutEffectItem] { plan?.shots == placedEffects.shots ? placedEffects.items : [] }

    var dayFraction: Double? {
        guard let i = dayIndex, let n = dayTotal, n > 0 else { return nil }
        return Double(i) / Double(n)
    }

    /// Number of started user messages = the turn a new trace event belongs to.
    var currentTurn: Int { messages.filter { $0.role == "user" && $0.queued != true }.count }

    /// Live progress line: the latest event of the running turn.
    var liveStep: String? { events.last { $0.turn == currentTurn && $0.kind != "note_replaced" }?.text }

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
        messages = []; plan = nil; busy = false; events = []; pending = nil
        placedEffects = ([], []); openEffect = nil
        openTraces = []; phaseToggles = [:]
        dayIndex = nil; dayTotal = nil
        guard let d = try? await api.cutSession(id), token == pollToken else { return }
        messages = d.messages
        plan = d.plan
        events = d.events ?? []
        pending = d.session.status == "waiting_for_input" ? d.session.pending : nil
        await refreshEffects(api)
        guard token == pollToken else { return }
        if d.session.status == "running" {
            busy = true; openTraces.insert(currentTurn)
            await poll(id, token, api)
        }
    }

    func refreshEffects(_ api: APIClient) async {
        guard let id = activeID, let shots = plan?.shots else { return }
        guard let r = try? await api.cutEffects(id), id == activeID else { return }
        placedEffects = (r.items, shots)
    }

    func deleteEffect(_ key: String, _ api: APIClient) async throws {
        guard let id = activeID else { return }
        try await api.deleteCutEffect(id, key: key)
        openEffect = nil
        await refreshEffects(api)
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
            activeID = nil; messages = []; plan = nil; busy = false; events = []; pending = nil
            UserDefaults.standard.removeObject(forKey: Self.activeKey)
            if let first = sessions.first { await open(first.id, api) }
        }
    }

    // MARK: Turns

    func send(_ raw: String, _ api: APIClient) async throws {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        if busy, let id = activeID {
            // The running poll picks it up; it waits its turn on the engine.
            messages.append(CutMessage(role: "user", content: text, queued: true))
            sends += 1
            defer { sends += 1 }
            do { try await api.sendCutMessage(id, text: text) } catch {
                if let i = messages.lastIndex(where: { $0.queued == true && $0.content == text }) {
                    messages.remove(at: i)
                }
                throw error
            }
            return
        }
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
        pending = nil; busy = true; dayIndex = nil; dayTotal = nil
        openTraces.insert(currentTurn)
        do { try await api.sendCutMessage(id, text: text) } catch {
            busy = false
            throw error
        }
        await poll(id, token, api)
        await refreshSessions(api)
    }

    /// Stop following the running turn. The backend has no cancel endpoint, so
    /// the turn keeps running there (and keeps recording its trace); reopening
    /// the session reattaches.
    func detach() {
        pollToken += 1
        busy = false; dayIndex = nil; dayTotal = nil; pending = nil
    }

    private func poll(_ id: Int, _ token: Int, _ api: APIClient) async {
        let deadline = Date().addingTimeInterval(60 * 60)
        while Date() < deadline {
            guard token == pollToken else { return }
            let before = sends
            if let d = try? await api.cutSession(id, eventsAfter: events.last?.id ?? 0) {
                guard token == pollToken else { return }
                let current = before == sends && before.isMultiple(of: 2)
                if let p = d.plan { plan = p }
                append(d.events ?? [])
                dayIndex = d.session.day_index; dayTotal = d.session.day_total
                if current { update(d.messages) }
                if current, d.session.status != "running" {
                    plan = d.plan
                    pending = d.session.pending
                    await refreshEffects(api)
                    guard token == pollToken else { return }
                    if before != sends { continue }  // a message sent meanwhile keeps the session running
                    finish()
                    return
                }
            }
            try? await Task.sleep(for: .seconds(1.5))
        }
        if token == pollToken, let d = try? await api.cutSession(id, eventsAfter: events.last?.id ?? 0) {
            messages = d.messages
            if let p = d.plan { plan = p }
            append(d.events ?? [])
        }
        finish()
    }

    /// Take the engine's messages; when a queued one starts, its trace opens
    /// and the finished turn's closes.
    private func update(_ new: [CutMessage]) {
        let before = currentTurn
        messages = new
        if currentTurn != before {
            openTraces.remove(before)
            openTraces.insert(currentTurn)
        }
    }

    private func append(_ new: [CutEvent]) {
        let last = events.last?.id ?? 0
        events += new.filter { $0.id > last }
    }

    private func finish() {
        busy = false; dayIndex = nil; dayTotal = nil
        openTraces.remove(currentTurn)
    }
}
