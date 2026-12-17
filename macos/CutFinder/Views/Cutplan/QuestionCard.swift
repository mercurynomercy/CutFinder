import SwiftUI

/// The director's pre-flight card: every missing parameter at once. Picks and
/// typed text are sent back as ordinary message text, the same as typing the answer.
struct QuestionCard: View {
    let fields: [CutField]
    let send: (String) -> Void
    // Labels, not values: "most recent shoot" and its day row send the same date.
    @State private var picked: [String: Set<String>] = [:]
    @State private var typed: [String: String] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(fields.filter(isShown), id: \.key) { field in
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
                    if !field.input_template.isEmpty || chosen(field).contains(where: { !$0.input_template.isEmpty }) {
                        textBox(field)
                    }
                }
            }
            Button("用这些选项") { submit() }
                .buttonStyle(.primary)
                .disabled(!isComplete)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Theme.rMedium).fill(Theme.card))
        .overlay(RoundedRectangle(cornerRadius: Theme.rMedium).strokeBorder(Theme.cardBorder))
    }

    private func chip(_ option: CutField.Option, _ field: CutField) -> some View {
        let on = chosen(field).contains(option)
        return Button(option.label) { toggle(option, field) }
            .buttonStyle(.ghost(active: on))
            .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func textBox(_ field: CutField) -> some View {
        let text = Binding(
            get: { typed[field.key] ?? "" },
            set: { value in
                typed[field.key] = value
                // A typed answer replaces the field's own buttons.
                if !field.input_template.isEmpty, !value.isEmpty { picked[field.key] = [] }
            })
        return TextField(field.input_hint, text: text)
            .textFieldStyle(.plain).font(Theme.body)
            .padding(.horizontal, 10).padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: Theme.rSmall).fill(Theme.fieldBG))
            .onSubmit { if isComplete { submit() } }
    }

    private var pickedType: CutField.Option? {
        fields.first { $0.key == "type" }.flatMap { chosen($0).first }
    }

    /// With the type still open, the order appears only for a type that has one.
    private func isShown(_ field: CutField) -> Bool {
        guard field.key == "order", fields.contains(where: { $0.key == "type" }) else { return true }
        return pickedType?.order_default.isEmpty == false
    }

    /// The user's picks, or the preselected option while there are none.
    private func chosen(_ field: CutField) -> [CutField.Option] {
        if let labels = picked[field.key] { return field.options.filter { labels.contains($0.label) } }
        let preset = field.key == "order" ? (pickedType?.order_default ?? field.selected) : field.selected
        return field.options.filter { $0.value == preset }
    }

    /// Multi options (specific days) combine with each other; any other pick is exclusive.
    private func toggle(_ option: CutField.Option, _ field: CutField) {
        var set = picked[field.key] ?? []
        if field.key == "order" {
            set = [option.label]   // always exactly one
        } else if set.contains(option.label) {
            set.remove(option.label)
        } else {
            let multi = Set(field.options.filter(\.multi).map(\.label))
            set = option.multi ? set.intersection(multi) : []
            set.insert(option.label)
        }
        picked[field.key] = set
        if !field.input_template.isEmpty { typed[field.key] = "" }
        if field.key == "type" { picked["order"] = nil }   // back to that type's default
    }

    /// Typed text without the separator the engine splits fields on.
    private func input(_ field: CutField) -> String {
        (typed[field.key] ?? "")
            .components(separatedBy: CharacterSet(charactersIn: "；;\n")).joined(separator: " ")
            .trimmingCharacters(in: .whitespaces)
    }

    private func part(_ field: CutField) -> String? {
        let text = input(field)
        if !field.input_template.isEmpty, !text.isEmpty {
            return field.input_template.replacingOccurrences(of: "{}", with: text)
        }
        let options = chosen(field)
        if let other = options.first(where: { !$0.input_template.isEmpty }) {
            return text.isEmpty ? other.value : other.input_template.replacingOccurrences(of: "{}", with: text)
        }
        return options.isEmpty ? nil : options.map(\.value).joined(separator: "、")
    }

    /// Something to send, and "其他" has its description.
    private var isComplete: Bool {
        let needsText = fields.contains { field in
            chosen(field).contains { !$0.input_template.isEmpty } && input(field).isEmpty
        }
        return !needsText && !answer.isEmpty
    }

    /// Fields joined by "；", days within one field by "、" (the engine reads both).
    private var answer: String {
        fields.filter(isShown).compactMap(part).joined(separator: "；")
    }

    private func submit() { send(answer) }
}
