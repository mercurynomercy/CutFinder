import Foundation
import Observation

/// Cut Assistance state (§3.15): conversations, the rough cut, and the Final Cut Pro project it works on. Lives on AppState so a running turn keeps
/// polling while the user is on another tab.
@MainActor @Observable
final class CutplanModel {
    var sessions: [CutSession] = []
    var activeID: Int?
    var messages: [CutMessage] = []
    var plan: CutPlan?
    /// The narration *plan* left out, by day.
    var unused: [UnusedDay] = []
    var busy = false
    /// The rough cut is on its way to Final Cut Pro.
    var sending = false
    /// The session's persisted generation trace, every turn, oldest first.
    var events: [CutEvent] = []
    /// Turns whose trace card is expanded. The running turn opens itself and
    /// closes when it finishes; the user can toggle any turn.
    var openTraces: Set<Int> = []
    /// Days of the rough cut whose card is expanded.
    var openDays: Set<String> = []
    /// Phases (`"<turn>/<phase id>"`) the user expanded or collapsed by hand;
    /// absent → the phase's default.
    var phaseToggles: [String: Bool] = [:]
    var pending: CutPending?
    var dayIndex: Int?
    var dayTotal: Int?
    /// Set while the rough cut is done and the reasons for the unused narration are being written.
    var reasons: (done: Int, total: Int)?
    var loaded = false
    /// nil → follow the window width (shown when wide); set by the user's toggle.
    var showSessions: Bool?
    var target: CutTarget?
    /// Versions the assistant made, oldest first.
    var edits: [AssistEdit] = []
    /// What the target's library contains, as last read.
    var finalCut: FinalCutLibrary?
    var readingLibrary = false

    private static let activeKey = "cutfinder.cut-active-session"
    private static let libraryKey = "cutfinder.fcp-library", eventKey = "cutfinder.fcp-event"
    private var pollToken = 0
    /// Bumped when a message to a running turn, or a new target, starts and ends its request
    /// (odd = in flight). A poll overlapping one may predate the stored message,
    /// so it must not replace what the user did or end the turn.
    private var sends = 0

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
        messages = []; plan = nil; unused = []; busy = false; events = []; pending = nil; target = nil; edits = []
        openTraces = []; openDays = []; phaseToggles = [:]
        dayIndex = nil; dayTotal = nil; reasons = nil
        guard let d = try? await api.cutSession(id), token == pollToken else { return }
        messages = d.messages
        plan = d.plan
        events = d.events ?? []
        target = d.target; edits = d.edits ?? []
        pending = d.session.status == "waiting_for_input" ? d.session.pending : nil
        if d.session.status == "running" {
            busy = true; openTraces.insert(currentTurn)
            await poll(id, token, api)
        }
    }

    func newSession(_ api: APIClient) async {
        guard let s = try? await api.createCutSession(title: "") else { return }
        await startInLastLibrary(s.id, api)
        await refreshSessions(api)
        await open(s.id, api)
    }

    func delete(_ id: Int, _ api: APIClient) async throws {
        try await api.deleteCutSession(id)
        await refreshSessions(api)
        if activeID == id {
            pollToken += 1
            activeID = nil; messages = []; plan = nil; unused = []; busy = false; events = []; pending = nil; target = nil; edits = []
            UserDefaults.standard.removeObject(forKey: Self.activeKey)
            if let first = sessions.first { await open(first.id, api) }
        }
    }

    // MARK: Final Cut Pro

    /// A new conversation sends its rough cut where the last one did.
    private func startInLastLibrary(_ id: Int, _ api: APIClient) async {
        let d = UserDefaults.standard
        guard let library = d.string(forKey: Self.libraryKey), let event = d.string(forKey: Self.eventKey),
              FileManager.default.fileExists(atPath: library) else { return }
        let t = CutTarget(library: library, event: event, project: "")
        if (try? await api.setCutTarget(id, t)) != nil, activeID == id { target = t }
    }

    func setTarget(_ t: CutTarget, _ api: APIClient) async throws {
        if activeID == nil { await newSession(api) }
        guard let id = activeID else { return }
        sends += 1
        defer { sends += 1 }
        try await api.setCutTarget(id, t)
        target = t
        UserDefaults.standard.set(t.library, forKey: Self.libraryKey)
        UserDefaults.standard.set(t.event, forKey: Self.eventKey)
    }

    /// Read the library's events and projects (it may be open in Final Cut Pro).
    func readLibrary(_ path: String, _ api: APIClient) async throws {
        readingLibrary = true
        defer { readingLibrary = false }
        finalCut = nil
        finalCut = try await api.finalCutProjects(library: path)
    }

    func sendCut(_ api: APIClient) async throws -> SentCut? {
        guard let id = activeID else { return nil }
        let sent = try await api.sendCut(id)
        if activeID == id { target?.project = sent.project }
        return sent
    }

    // MARK: Unused narration

    func loadUnused(_ api: APIClient) async {
        guard let id = activeID, plan != nil, let days = try? await api.unusedClips(id), activeID == id else { return }
        unused = days
    }

    func setAddedBack(_ clip: Int, _ on: Bool, _ api: APIClient) async throws {
        guard let id = activeID else { return }
        let new = try await api.setAddedBack(id, clip: clip, on)
        guard activeID == id else { return }
        plan = new
        await loadUnused(api)
    }

    /// Runs something on the engine that is not a message, and follows it.
    func run(_ api: APIClient, _ start: (Int) async throws -> Void) async throws {
        guard let id = activeID, !busy else { return }
        pollToken += 1
        busy = true
        do { try await start(id) } catch {
            busy = false
            throw error
        }
        await poll(id, pollToken, api)
    }

    // MARK: Turns

    func send(_ raw: String, pictures: [Data] = [], _ api: APIClient) async throws {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty || !pictures.isEmpty else { return }
        if busy, let id = activeID {
            // The running poll picks it up; it waits its turn on the engine.
            messages.append(CutMessage(role: "user", content: text, queued: true))
            sends += 1
            defer { sends += 1 }
            do { try await api.sendCutMessage(id, text: text, pictures: pictures) } catch {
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
            await startInLastLibrary(s.id, api)
            UserDefaults.standard.set(s.id, forKey: Self.activeKey)
            await refreshSessions(api)
        }
        guard let id else { return }
        pollToken += 1
        let token = pollToken
        messages.append(CutMessage(role: "user", content: text))
        pending = nil; busy = true; dayIndex = nil; dayTotal = nil; reasons = nil
        openTraces.insert(currentTurn)
        do { try await api.sendCutMessage(id, text: text, pictures: pictures) } catch {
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
        busy = false; dayIndex = nil; dayTotal = nil; reasons = nil; pending = nil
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
                if let done = d.session.reasons_done, let total = d.session.reasons_total {
                    // The cut was just sent: the target can be changed again, so show the new project.
                    if reasons == nil { target = d.target; edits = d.edits ?? [] }
                    reasons = (done, total)
                } else { reasons = nil }
                if current { update(d.messages) }
                if current, d.session.status != "running" {
                    plan = d.plan
                    target = d.target; edits = d.edits ?? []
                    pending = d.session.pending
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
        busy = false; dayIndex = nil; dayTotal = nil; reasons = nil
        openTraces.remove(currentTurn)
    }
}
