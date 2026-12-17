import SwiftUI

/// The director's pre-flight card: every missing parameter at once. Picks are
/// sent back as ordinary message text, the same as typing the answer.
struct QuestionCard: View {
    let fields: [CutField]
    let send: (String) -> Void
    // Labels, not values: "most recent shoot" and its day row send the same date.
    @State private var picked: [String: Set<String>] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(fields, id: \.key) { field in
                VStack(alignment: .leading, spacing: 6) {
                    Text(field.title).font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text2)
                    FlowLayout(spacing: 6) {
                        ForEach(field.options.filter { !$0.multi }, id: \.label) { chip($0, field) }
                    }
                    let days = field.options.filter(\.multi)
                    if !days.isEmpty {
                        Text("指定日期").font(Theme.caption).foregroundStyle(Theme.text3)
                        ScrollView {
                            VStack(alignment: .leading, spacing: 2) {
                                ForEach(days, id: \.label) { chip($0, field) }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(height: min(CGFloat(days.count) * 27, 135))
                    }
                }
            }
            Button("用这些选项") { send(answer) }
                .buttonStyle(.primary)
                .disabled(answer.isEmpty)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.rMedium).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
    }

    private func chip(_ option: CutField.Option, _ field: CutField) -> some View {
        let on = picked[field.key]?.contains(option.label) == true
        return Button(option.label) { toggle(option, field) }
            .buttonStyle(.ghost(active: on))
            .accessibilityAddTraits(on ? .isSelected : [])
    }

    /// Multi options (specific days) combine with each other; any other pick is exclusive.
    private func toggle(_ option: CutField.Option, _ field: CutField) {
        var set = picked[field.key] ?? []
        if set.contains(option.label) {
            set.remove(option.label)
        } else {
            let multi = Set(field.options.filter(\.multi).map(\.label))
            set = option.multi ? set.intersection(multi) : []
            set.insert(option.label)
        }
        picked[field.key] = set
    }

    /// Fields joined by "；", days within one field by "、" (the engine reads both).
    private var answer: String {
        fields.compactMap { field in
            let values = field.options.filter { picked[field.key]?.contains($0.label) == true }.map(\.value)
            return values.isEmpty ? nil : values.joined(separator: "、")
        }
        .joined(separator: "；")
    }
}
