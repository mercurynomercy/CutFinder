import SwiftUI

/// One phase of a turn's trace: preparation, one shooting day, or the review.
struct TracePhase: Identifiable {
    enum Kind { case prep, day, review }
    let id: String
    let kind: Kind
    let day: String
    var events: [CutEvent]

    static let reviewKinds: Set<String> = ["review", "review_ok", "review_failed", "critic_issue", "critic_redo", "critic_done", "note_replaced"]

    /// Split a turn's events into phases, in order of first appearance.
    static func phases(_ events: [CutEvent]) -> [TracePhase] {
        var out: [TracePhase] = []
        for e in events {
            let kind: Kind = reviewKinds.contains(e.kind) ? .review : e.day.isEmpty ? .prep : .day
            let key = kind == .review ? "review" : kind == .prep ? "prep" : "day-\(e.day)"
            if let i = out.firstIndex(where: { $0.id == key }) { out[i].events.append(e) }
            else { out.append(TracePhase(id: key, kind: kind, day: kind == .day ? e.day : "", events: [e])) }
        }
        return out
    }
}

/// The director's step-by-step trace for one turn. Persisted by the engine, so
/// it survives switching conversations and restarting the app.
struct GenerationTrace: View {
    @Environment(AppState.self) private var app
    let turn: Int
    let events: [CutEvent]
    let running: Bool

    var body: some View {
        let m = app.cut
        let open = m.openTraces.contains(turn)
        let phases = TracePhase.phases(events)
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Button {
                    withAnimation(Theme.animation) {
                        if open { m.openTraces.remove(turn) } else { m.openTraces.insert(turn) }
                    }
                } label: {
                    HStack(spacing: 6) {
                        if running { ProgressView().controlSize(.mini) }
                        Text(title(phases))
                            .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text2)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .semibold)).foregroundStyle(Theme.text3)
                            .rotationEffect(.degrees(open ? 180 : 0))
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                Spacer()
                elapsed
                if running {
                    Button("停止跟踪") { m.detach() }
                        .buttonStyle(.plain).font(Theme.caption).foregroundStyle(Theme.text2)
                        .help("后台仍会继续生成；重新打开这个对话即可继续查看")
                }
            }
            if running && !open {
                Text(m.liveStep ?? String(localized: "思考中…"))
                    .font(Theme.caption).foregroundStyle(Theme.text2).lineLimit(1)
            }
            if open {
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(Array(phases.enumerated()), id: \.element.id) { i, p in
                        PhaseView(turn: turn, phase: p, start: start,
                                  current: running && i == phases.count - 1)
                    }
                }
            }
            if running {
                ProgressBar(value: m.dayFraction ?? 0, color: Theme.accent)
                    .opacity(m.dayFraction == nil ? 0.35 : 1)
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Theme.rMedium).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
    }

    private var start: Date? { ISODate.parse(events.first?.created_at) }

    private func title(_ phases: [TracePhase]) -> String {
        let steps = events.filter { $0.kind != "note_replaced" }.count
        if running { return String(localized: "正在处理 · \(steps) 步") }
        var s = String(localized: "生成过程 · \(steps) 步")
        let days = phases.filter { $0.kind == .day }.count
        if days > 0 { s += String(localized: " · \(days) 天") }
        let redone = events.filter { $0.kind == "critic_done" && $0.data.ok == true }.count
        if redone > 0 { s += String(localized: " · 审片改了 \(redone) 处") }
        return s
    }

    @ViewBuilder private var elapsed: some View {
        if let start {
            if running {
                TimelineView(.periodic(from: .now, by: 1)) { ctx in
                    Text(Fmt.clock(ctx.date.timeIntervalSince(start)))
                        .font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
                }
            } else if let end = ISODate.parse(events.last?.created_at) {
                Text("用时 \(Fmt.clock(end.timeIntervalSince(start)))")
                    .font(.system(size: 11).monospacedDigit()).foregroundStyle(Theme.text3)
            }
        }
    }
}

private struct PhaseView: View {
    @Environment(AppState.self) private var app
    let turn: Int
    let phase: TracePhase
    let start: Date?
    let current: Bool

    var body: some View {
        let m = app.cut
        let key = "\(turn)/\(phase.id)"
        // Day phases hold the per-clip tool calls: collapsed unless running.
        let open = m.phaseToggles[key] ?? (phase.kind != .day || current)
        VStack(alignment: .leading, spacing: 4) {
            Button {
                withAnimation(Theme.animation) { m.phaseToggles[key] = !open }
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold))
                        .rotationEffect(.degrees(open ? 0 : -90))
                        .foregroundStyle(Theme.text3).frame(width: 10)
                    Text(title).font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text)
                    Text(caption).font(Theme.caption).foregroundStyle(Theme.text3).lineLimit(1)
                    Spacer(minLength: 0)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if open {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(phase.events) { e in row(e) }
                }
                .padding(.leading, 10)
                .overlay(alignment: .leading) { Rectangle().fill(Theme.divider).frame(width: 1).padding(.leading, 4) }
            }
        }
    }

    private var title: String {
        switch phase.kind {
        case .prep: String(localized: "准备")
        case .review: String(localized: "审片")
        case .day: Fmt.day(phase.day)
        }
    }

    private var caption: String {
        var parts: [String] = []
        switch phase.kind {
        case .day:
            if let c = phase.events.first(where: { $0.kind == "day_start" })?.data.clips { parts.append(String(localized: "\(c) 个片段")) }
            let steps = phase.events.filter { $0.kind == "step" }.count
            if steps > 0 { parts.append(String(localized: "\(steps) 步")) }
            if let s = phase.events.last(where: { $0.kind == "day_done" })?.data.shots { parts.append(String(localized: "选了 \(s) 个镜头")) }
            if phase.events.contains(where: { $0.kind == "day_failed" }) { parts.append(String(localized: "失败")) }
        case .review:
            let n = phase.events.filter { $0.kind == "critic_issue" }.count
            if n > 0 { parts.append(String(localized: "\(n) 条意见")) }
            else if phase.events.contains(where: { $0.kind == "review_ok" }) { parts.append(String(localized: "没有意见")) }
            else if phase.events.contains(where: { $0.kind == "review_failed" }) { parts.append(String(localized: "没有审成")) }
        case .prep: break
        }
        if let a = ISODate.parse(phase.events.first?.created_at), let b = ISODate.parse(phase.events.last?.created_at), b > a {
            parts.append(Fmt.clock(b.timeIntervalSince(a)))
        }
        return parts.joined(separator: " · ")
    }

    @ViewBuilder private func row(_ e: CutEvent) -> some View {
        switch e.kind {
        case "day_start", "critic_redo":
            EmptyView()  // the phase header / the following result already says it
        case "critic_issue":
            (Text(Fmt.day(e.day)).fontWeight(.semibold) + Text("  \(e.data.issue ?? "") → \(e.data.action ?? "")"))
                .font(Theme.caption).foregroundStyle(Theme.text)
                .padding(.horizontal, 8).padding(.vertical, 5)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 6).fill(Theme.warning.opacity(0.08)))
                .textSelection(.enabled)
        case "note_replaced":
            ReplacedNote(event: e, key: "\(turn)/note-\(e.id)")
        default:
            let isLast = e.id == phase.events.last?.id
            let warn = ["fallback", "day_failed", "review_failed"].contains(e.kind) || e.data.ok == false
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: current && isLast ? "circle.dotted" : warn ? "exclamationmark" : "checkmark")
                    .font(.system(size: 9, weight: .bold))
                    .foregroundStyle(current && isLast ? Theme.accent : warn ? Theme.warning : Theme.success)
                    .frame(width: 12)
                Text(Self.stripDayPrefix(e.data.detail ?? e.text)).font(Theme.caption)
                    .foregroundStyle(current && isLast ? Theme.text2 : Theme.text3)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Spacer(minLength: 4)
                if let start, let t = ISODate.parse(e.created_at) {
                    Text(Fmt.clock(t.timeIntervalSince(start)))
                        .font(.system(size: 10).monospacedDigit()).foregroundStyle(Theme.text3)
                }
            }
        }
    }

    /// "第 2/3 天（2026-08-29）· …" / "Day 2/3 (2026-08-29) · …" → "…"; the phase header already names the day.
    static func stripDayPrefix(_ s: String) -> String {
        for pattern in [#"^第 \d+/\d+ 天（[^）]*）\s*·?\s*"#, #"^Day \d+/\d+ \([^)]*\)\s*·?\s*"#] {
            if let r = s.range(of: pattern, options: .regularExpression) {
                let rest = String(s[r.upperBound...])
                return rest.isEmpty ? s : rest
            }
        }
        return s
    }
}

/// A note the review replaced, kept as history.
private struct ReplacedNote: View {
    @Environment(AppState.self) private var app
    let event: CutEvent
    let key: String

    var body: some View {
        let m = app.cut
        let open = m.phaseToggles[key] ?? false
        VStack(alignment: .leading, spacing: 4) {
            Button {
                withAnimation(Theme.animation) { m.phaseToggles[key] = !open }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "clock.arrow.circlepath").font(.system(size: 9)).frame(width: 12)
                    Text("\(Fmt.day(event.day)) 审片前的笔记")
                    Image(systemName: "chevron.down").font(.system(size: 8, weight: .semibold))
                        .rotationEffect(.degrees(open ? 0 : -90))
                }
                .font(Theme.caption).foregroundStyle(Theme.text3)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if open {
                VStack(alignment: .leading, spacing: 4) {
                    if !event.text.isEmpty { Text(event.text) }
                    ForEach(event.data.todo ?? [], id: \.self) { Text("· \($0)") }
                }
                .font(Theme.caption).foregroundStyle(Theme.text3)
                .textSelection(.enabled)
                .padding(.leading, 18)
                .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}
