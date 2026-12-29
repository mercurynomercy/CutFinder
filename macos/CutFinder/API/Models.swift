import Foundation

// Mirrors the JSON shapes in backend/cutfinder/api/{routes,schemas,settings_routes,library_routes}.py.

nonisolated enum RollType: String, Codable, Sendable, CaseIterable {
    case a, b, photo

    var label: String {
        switch self {
        case .a: "A-roll"
        case .b: "B-roll"
        case .photo: String(localized: "照片")
        }
    }
}

nonisolated struct TagItem: Codable, Hashable, Sendable {
    var name: String
    var source: String = "manual"  // "auto" | "manual"
}

nonisolated struct ClipSummary: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    let source_path: String
    var library_path: String?
    var roll_type: String
    var summary: String?
    var description: String?
    var duration_s: Double?
    var thumbnail_path: String?
    var status: String
    var capture_time: String?
    var date_source: String?
    var has_keyframes: Bool?
    var tags: [TagItem]?

    var roll: RollType? { RollType(rawValue: roll_type) }
    /// The renamed library copy's filename when present, else the source name.
    var displayName: String { ((library_path ?? source_path) as NSString).lastPathComponent }
    var playablePath: String { library_path ?? source_path }
    var captureDate: Date? { ISODate.parse(capture_time) }
    var text: String? { (summary?.isEmpty == false ? summary : nil) ?? (description?.isEmpty == false ? description : nil) }
    var tagNames: [String] { tags?.map(\.name) ?? [] }
}

nonisolated struct Segment: Codable, Hashable, Sendable {
    let start_s: Double
    let end_s: Double
    let text: String
}

nonisolated struct Transcript: Codable, Hashable, Sendable {
    var full_text: String = ""
    var segments: [Segment] = []
}

nonisolated struct Keyframe: Codable, Hashable, Sendable {
    let rank: Int
    let start_s: Double
    let end_s: Double
    let reason: String?
    let source: String?
    let has_frame: Bool
}

nonisolated struct ClipDetail: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    let source_path: String
    var library_path: String?
    var roll_type: String
    var roll_source: String?
    var summary: String?
    var description: String?
    var duration_s: Double?
    var width: Int?
    var height: Int?
    var fps: Double?
    var codec: String?
    var thumbnail_path: String?
    var status: String
    var error: String?
    var capture_time: String?
    var date_source: String?
    var tags: [TagItem]
    var transcript: Transcript?
    var keyframes: [Keyframe]?

    var roll: RollType? { RollType(rawValue: roll_type) }
    var displayName: String { ((library_path ?? source_path) as NSString).lastPathComponent }
    var playablePath: String { library_path ?? source_path }
    var captureDate: Date? { ISODate.parse(capture_time) }
}

nonisolated struct JobItem: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    var kind: String?
    var status: String
    var total: Int
    var done: Int
    var failed: Int
    var error: String?
    var started_at: String?
    var finished_at: String?
    var stage: String?

    var isActive: Bool { status == "queued" || status == "running" || status == "pending" }
    var isTerminal: Bool { ["done", "failed", "cancelled"].contains(status) }
    var progress: Double { total > 0 ? min(1, Double(done) / Double(total)) : 0 }

    var kindLabel: String {
        switch kind {
        case "scan": String(localized: "扫描")
        case "reanalyze": String(localized: "重新分析")
        case "keyframes": String(localized: "关键帧")
        case "subtitle": String(localized: "字幕")
        case "cutplan": String(localized: "剪辑助手")
        case "cover": String(localized: "封面")
        default: kind ?? "—"
        }
    }

    var statusLabel: String {
        switch status {
        case "queued", "pending": String(localized: "排队中")
        case "running": String(localized: "进行中")
        case "paused": String(localized: "已暂停")
        case "done": String(localized: "已完成")
        case "failed": String(localized: "失败")
        case "cancelled": String(localized: "已取消")
        default: status
        }
    }
}

nonisolated struct JobsResponse: Codable, Sendable {
    let jobs: [JobItem]
    let paused: Bool
}

nonisolated struct JobRef: Codable, Sendable {
    let job_id: Int
    var count: Int?
}

nonisolated struct LogEntry: Codable, Identifiable, Hashable, Sendable {
    let seq: Int
    let time: Double
    let level: String
    let name: String
    let message: String
    var id: Int { seq }
}

nonisolated struct LogsResponse: Codable, Sendable {
    let logs: [LogEntry]
    let last_seq: Int
}

nonisolated struct LibraryResponse: Codable, Sendable {
    let library_path: String?
}

nonisolated struct OrphanClip: Codable, Sendable {
    let id: Int
}

nonisolated struct OrphansResponse: Codable, Sendable {
    let library_reachable: Bool
    let orphans: [OrphanClip]
}

nonisolated struct DeleteOrphansResponse: Codable, Sendable {
    let deleted: Int
}

nonisolated struct RollCorrection: Codable, Sendable {
    let library_path: String?
}

/// Editable preferences (the subset the Settings screen exposes).
/// GET /settings merges per-library prefs with the machine-global keys.
nonisolated struct Prefs: Codable, Equatable, Sendable {
    var source_folders: [String] = []
    var extensions: [String] = []
    var photo_extensions: [String] = []
    var whisper_model: String = ""
    var transcription_engine: String = "whisper"
    var qwen_asr_model: String = ""
    var qwen_aligner_model: String = ""
    var qwen_max_chunk_s: Double = 60
    var broll_frame_count: Int = 5
    var vad_threshold: Double = 0.35
    var output_language: String = "zh"
    var keyframe_count: Int = 3
    var keyframe_auto: Bool = false
    var vocal_separation: Bool = false
    var OPENAI_BASE_URL: String = ""
    var OPENAI_API_KEY: String = ""  // "***MASKED***" when configured
    var TEXT_MODEL: String = ""
    var VISION_MODEL: String = ""
    var reasoning_effort: String = ""  // "" = don't send one
    var cut_director_mode: String = "agent"
    var cut_max_tool_rounds: Int = 0
    var cut_critic_enabled: Bool = true
    var cut_effects_enabled: Bool = true
    var cut_vision_budget: Int = 0
    var cut_max_output_tokens: Int = 65_536  // per model reply, thinking included
    var cut_lean_token_budget: Int = 0  // 0 = no limit
    var cut_staged_token_budget: Int = 0  // 0 = no limit
    var models_dir: String = ""  // "" = engine default (<repo>/models)

    static let masked = "***MASKED***"

    init() {}

    // Tolerate missing keys (older libraries / backend versions).
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func v<T: Decodable>(_ k: CodingKeys, _ d: T) -> T { (try? c.decodeIfPresent(T.self, forKey: k)) ?? d }
        source_folders = v(.source_folders, [])
        extensions = v(.extensions, [])
        photo_extensions = v(.photo_extensions, [])
        whisper_model = v(.whisper_model, "")
        transcription_engine = v(.transcription_engine, "whisper")
        qwen_asr_model = v(.qwen_asr_model, "")
        qwen_aligner_model = v(.qwen_aligner_model, "")
        qwen_max_chunk_s = v(.qwen_max_chunk_s, 60)
        broll_frame_count = v(.broll_frame_count, 5)
        vad_threshold = v(.vad_threshold, 0.35)
        output_language = v(.output_language, "zh")
        keyframe_count = v(.keyframe_count, 3)
        keyframe_auto = v(.keyframe_auto, false)
        vocal_separation = v(.vocal_separation, false)
        OPENAI_BASE_URL = v(.OPENAI_BASE_URL, "")
        OPENAI_API_KEY = v(.OPENAI_API_KEY, "")
        TEXT_MODEL = v(.TEXT_MODEL, "")
        VISION_MODEL = v(.VISION_MODEL, "")
        reasoning_effort = v(.reasoning_effort, "")
        cut_director_mode = v(.cut_director_mode, "agent")
        cut_max_tool_rounds = v(.cut_max_tool_rounds, 0)
        cut_critic_enabled = v(.cut_critic_enabled, true)
        cut_effects_enabled = v(.cut_effects_enabled, true)
        cut_vision_budget = v(.cut_vision_budget, 0)
        cut_lean_token_budget = v(.cut_lean_token_budget, 0)
        cut_staged_token_budget = v(.cut_staged_token_budget, 0)
        cut_max_output_tokens = v(.cut_max_output_tokens, 65_536)
        models_dir = v(.models_dir, "")
    }
}

nonisolated struct SettingsResponse: Codable, Sendable {
    let prefs: Prefs
}

nonisolated struct ModelsStatus: Codable, Equatable, Sendable {
    struct Entry: Codable, Equatable, Sendable {
        let repo: String
        let path: String
        let local: Bool
        let ready: Bool
        let size_bytes: Int64
        let url: String?
    }
    let dir: String
    let default_dir: String
    let exists: Bool
    let free_bytes: Int64
    let models: [String: Entry]
}

nonisolated struct ConnectionTestResult: Codable, Sendable {
    let ok: Bool
    var models: [String]?
    var missing: [String]?
    var error: String?
}

// MARK: - Rough cut (/api/cut)

nonisolated struct CutPending: Codable, Hashable, Sendable {
    var kind: String
    var question: String
    var options: [String]
    var fields: [CutField]?     // pre-flight card: every missing parameter
    var edits: [TimelineEdit]?  // cuts to confirm
}

/// One cut of the Final Cut Pro timeline, proposed or made.
nonisolated struct TimelineEdit: Codable, Hashable, Sendable {
    struct Side: Codable, Hashable, Sendable {
        var path: String
        var start_s: Double
        var end_s: Double
    }
    var op: String              // delete | split | move | insert
    var label: String
    var words: String           // what is said or shown there
    var warning: String
    var sides: [Side]           // empty: nothing to play
}

nonisolated struct CutField: Codable, Hashable, Sendable {
    struct Option: Codable, Hashable, Sendable {
        var label: String
        var value: String       // sent back as message text
        var multi: Bool
        var input_template: String  // non-empty: picking it opens a text box; "{}" takes the text
        var order_default: String   // type options: preselected order; "" hides the order field
    }
    var key: String
    var title: String
    var options: [Option]
    var input_template: String      // non-empty: an always-visible text box
    var input_hint: String
    var selected: String            // preselected option value
}

nonisolated struct CutSession: Codable, Identifiable, Hashable, Sendable {
    let id: Int
    var title: String
    var status: String          // idle | running | error | waiting_for_input
    var progress: String?
    var day_index: Int?
    var day_total: Int?
    var reasons_done: Int?      // set while only the reasons for unused narration are left to write
    var reasons_total: Int?
    var pending: CutPending?
    var created_at: String?
    var updated_at: String?
}

nonisolated struct CutMessage: Codable, Hashable, Sendable {
    var role: String
    var content: String
    var created_at: String?
    var queued: Bool?           // user message whose turn has not started
    var images: [String]?       // paths of the pictures sent with it
}

/// Something the user asked the assistant to remember.
nonisolated struct MemoryEntry: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var text: String
}

nonisolated struct MemoryResponse: Codable, Sendable { var entries: [MemoryEntry] }

nonisolated struct CutShot: Codable, Hashable, Sendable {
    var roll: String
}

/// Where a conversation works in Final Cut Pro.
nonisolated struct CutTarget: Codable, Hashable, Sendable {
    var library: String         // path of the .fcpbundle
    var event: String
    var project: String         // "" until the first rough cut was sent
}

nonisolated struct EditedEffect: Codable, Hashable, Sendable {
    var key: String
    var label: String
    var start_s: Double
    var dur_s: Double
}

/// One new project version made by the assistant.
nonisolated struct AssistEdit: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var from_project: String
    var to_project: String
    var added: [EditedEffect]
    var removed: [EditedEffect]
    var changed: [EditedEffect]?
    var cuts: [TimelineEdit]?
    var warnings: [String]
    var created_at: String
}

nonisolated struct FinalCutLibrary: Codable, Hashable, Sendable {
    struct Project: Codable, Hashable, Sendable {
        var event: String
        var name: String
        var modified: String
    }
    var events: [String]
    var projects: [Project]     // most recently changed first
}

nonisolated struct SentCut: Codable, Sendable {
    var project: String
    var effects: Int
    var notes: [String]         // left out before sending
    var lost: [String]          // not taken over by Final Cut Pro
}

nonisolated struct CutPlan: Codable, Hashable, Sendable {
    var shots: [CutShot]
    var total_s: Double
    var target_min_s: Double?
    var target_max_s: Double?
    var within_target: Bool
    var note: String
    var markdown: String
    var failed_days: [FailedDay]?
    var day_notes: [DayNote]?   // nil on plans made before per-day notes
    var added: [Int]?           // clips the user put back
}

/// The director's current note for one shooting date.
nonisolated struct DayNote: Codable, Hashable, Sendable {
    var date: String
    var text: String
    var todo: [String]
    var revised: Bool
    var clips: [NamedClip]?     // the clips the text names
}

nonisolated struct NamedClip: Codable, Hashable, Sendable {
    var name: String
    var path: String
}

/// A kept clip that says the same as an unused one.
nonisolated struct SameClip: Codable, Hashable, Sendable {
    var name: String
    var path: String
    var start_s: Double
}

/// Narration a day of the rough cut left out.
nonisolated struct UnusedClip: Codable, Hashable, Sendable, Identifiable {
    var clip_id: Int
    var name: String            // "A-0003"
    var path: String
    var time: String            // "HH:MM"
    var duration_s: Double
    var text: String
    var says: String            // the same in a few words
    var kind: String            // why it was left out; "" when no reason was written for it
    var reason: String          // without a kind, what the note says about it, if anything
    var same_as: [SameClip]
    var doubtful: Bool
    var used_in: [Int]          // earlier versions of the day that had it
    var group: String           // look | other | silent
    var added: Bool

    var id: Int { clip_id }
}

nonisolated struct UnusedDay: Codable, Hashable, Sendable {
    var date: String
    var kept: Int
    var missing: Int            // clips without a reason of their own
    var later: Bool             // some reasons were written on request for an older cut
    var clips: [UnusedClip]
}

nonisolated struct UnusedResponse: Codable, Sendable { var days: [UnusedDay] }
nonisolated struct PlanResponse: Codable, Sendable { var plan: CutPlan }

/// One persisted step of a director turn (the generation trace).
nonisolated struct CutEvent: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var turn: Int
    var kind: String            // step | day_start | day_done | day_failed | fallback | review | review_ok | review_failed | critic_issue | critic_redo | critic_done | note_replaced
    var day: String
    var text: String
    var data: Payload
    var created_at: String

    /// The fields the director puts in `data`; all optional.
    struct Payload: Codable, Hashable, Sendable {
        var detail: String?
        var clips: Int?
        var shots: Int?
        var issue: String?
        var action: String?
        var todo: [String]?
        var ok: Bool?
        var kept: Bool?
        var reason: String?
    }
}

nonisolated struct FailedDay: Codable, Hashable, Sendable {
    var date: String
    var reason: String
}

nonisolated struct CutSessionDetail: Codable, Sendable {
    var session: CutSession
    var messages: [CutMessage]
    var plan: CutPlan?
    var events: [CutEvent]?
    var target: CutTarget?
    var edits: [AssistEdit]?
}

nonisolated struct CutSessionsResponse: Codable, Sendable { var sessions: [CutSession] }

// MARK: - Subtitles

nonisolated struct SubtitleResult: Codable, Sendable {
    var job_id: Int
    var status: String
    var files: [String]
}

nonisolated struct ModelReady: Codable, Sendable { var ready: Bool }

// MARK: - Covers

nonisolated struct CoverItem: Codable, Identifiable, Sendable {
    var index: Int
    var title: String
    var subtitle: String
    var preview_path: String
    var has_cutout: Bool
    var files: [String: String]
    var id: Int { index }
}

nonisolated struct CoverResult: Codable, Sendable {
    var job_id: Int
    var status: String
    var source_height: Int
    var reused: Bool
    var covers: [CoverItem]
}

nonisolated struct CoverExport: Codable, Sendable { var files: [String] }

// MARK: - Effects library

nonisolated struct EffectItem: Codable, Identifiable, Sendable {
    var id: String
    var name: String
    var source: String       // "builtin" | "custom"
    var category: String
    var use_when: [String]
    var keywords: [String]
    var enabled: Bool
    var duration_s: Double
    var single: Bool?        // one part of another effect, only used when asked for by name
    var sound: String?       // a sound of the library it plays instead of its own
    var limits: [String]     // "face" | "person_mask" | "headroom" | "short_caption" | "caption_room" | "scene" | "sdr"
    var preview: String?
    var poster: String?
}

nonisolated struct EffectsResponse: Codable, Sendable {
    var dir: String
    var enabled: Bool        // the switch for all effects
    var effects: [EffectItem]
}

// MARK: - Sound library

nonisolated struct SoundItem: Codable, Identifiable, Sendable {
    var id: String
    var name: String
    var aliases: [String]
    var scenes: [String]
    var kind: String         // "sound" | "card" | "reaction"
    var duration_s: Double
    var gain_db: Double
    var origin: String       // name of the file it was made from
    var enabled: Bool
    var file: String
    var picture: String?
    var poster: String?
}

nonisolated struct SoundsResponse: Codable, Sendable {
    var dir: String
    var sounds: [SoundItem]
}

/// One sound cut out of a collection, not in the library yet.
nonisolated struct SoundPiece: Codable, Identifiable, Sendable {
    var key: String
    var name: String
    var duration_s: Double
    var file: String
    var known: String        // the same sound in the library, "" when it is new
    var id: String { key }
}

// MARK: - Dates

nonisolated enum ISODate {
    /// Parse a backend ISO timestamp. With an offset/Z it is an instant; without
    /// one it is read as local time (same as `new Date()` in the old web UI).
    // Formatters are expensive to create; parsing with a shared instance is thread-safe.
    nonisolated(unsafe) private static let isoFrac: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]; return f
    }()
    nonisolated(unsafe) private static let iso: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime]; return f
    }()
    private static let local: [DateFormatter] = ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss",
                                                 "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd"].map { fmt in
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX"); f.timeZone = .current; f.dateFormat = fmt
        return f
    }
    nonisolated(unsafe) private static let cache = NSCache<NSString, NSDate>()  // NSCache is thread-safe

    static func parse(_ s: String?) -> Date? {
        guard let s, !s.isEmpty else { return nil }
        if let hit = cache.object(forKey: s as NSString) { return hit as Date }
        var d = isoFrac.date(from: s) ?? iso.date(from: s)
        if d == nil { for f in local { if let x = f.date(from: s) { d = x; break } } }
        if let d { cache.setObject(d as NSDate, forKey: s as NSString) }
        return d
    }

    /// Local calendar day `yyyy-MM-dd` — the shooting day used for grouping and library folders.
    static func dayKey(_ d: Date?) -> String? {
        guard let d else { return nil }
        let c = Calendar.current.dateComponents([.year, .month, .day], from: d)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }
}
