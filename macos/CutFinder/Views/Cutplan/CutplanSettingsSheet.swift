import SwiftUI

/// Director generation options (library prefs) + the machine-global director prompt.
struct CutplanSettingsSheet: View {
    @Environment(AppState.self) private var app
    @Environment(\.dismiss) private var dismiss
    @State private var prefs = Prefs()
    @State private var prompt = ""
    @State private var promptIsDefault = true
    @State private var loaded = false
    @State private var saving = false

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("粗剪导演设置").font(Theme.title)
                Spacer()
                Text(promptIsDefault ? "正在使用默认 prompt" : "正在使用自定义 prompt")
                    .font(Theme.caption).foregroundStyle(promptIsDefault ? Theme.text3 : Theme.accent)
            }
            .padding(.horizontal, 20).frame(height: 52)
            Divider()
            if loaded {
                Form {
                    Section("生成方式") {
                        Picker("生成模式", selection: $prefs.cut_director_mode) {
                            Text("Agent（更精细）").tag("agent")
                            Text("快速（每天一次）").tag("staged")
                        }
                        hint(String(localized: "Agent：每个拍摄日期跑一个 scoped 工具环（更精细，收不了口时自动回落到快速模式）。快速：每天一次结构化补全（更快、更糙）。"))
                        if prefs.cut_director_mode == "agent" {
                            Stepper(value: $prefs.cut_max_tool_rounds, in: 1...200) {
                                LabeledContent("单天最多工具轮数", value: "\(prefs.cut_max_tool_rounds)")
                            }
                            hint(String(localized: "单天 agent 在强制收口（或回落快速模式）前最多可用的工具调用轮数。越大越有余地深挖、但更慢。"))
                            Stepper(value: $prefs.cut_lean_token_budget, in: 1000...200_000, step: 1000) {
                                LabeledContent("单日素材目录上限（token）", value: "\(prefs.cut_lean_token_budget)")
                            }
                            hint(String(localized: "Agent 模式下这一天能看到的素材目录大小（每片段一行摘要，台词按需用工具取）。越大越不会在素材多的日子丢片段。"))
                        } else {
                            Stepper(value: $prefs.cut_staged_token_budget, in: 1000...200_000, step: 1000) {
                                LabeledContent("单日素材目录上限（token）", value: "\(prefs.cut_staged_token_budget)")
                            }
                            hint(String(localized: "快速模式会把台词内联进目录，所以比 Agent 模式填得更快。越大送进模型的台词越完整，本地推理开销也越高。"))
                        }
                        Picker("镜头顺序", selection: $prefs.cut_timeline_order) {
                            Text("严格按拍摄时间").tag("strict")
                            Text("可打乱时间").tag("free")
                        }
                        hint(String(localized: "严格：A-roll 口播一定按拍摄时间先后排列（生成后系统还会再按时间校正一遍），B-roll 跟着所属的口播走。可打乱：允许按叙事/主题重新组织当天的镜头。"))
                        Toggle("审片复检", isOn: $prefs.cut_critic_enabled)
                        hint(String(localized: "分镜表拼好后，额外跑一轮审片：检查节奏、叙事连贯、A/B-roll 配比，并对点名的日期重做一遍。会多一次模型调用。"))
                        Stepper(value: $prefs.cut_vision_budget, in: 0...100) {
                            LabeledContent(String(localized: "视觉确认次数"), value: prefs.cut_vision_budget == 0 ? String(localized: "不限") : "\(prefs.cut_vision_budget)")
                        }
                        hint(String(localized: "每份分镜表里现场看 B-roll 画面的最大次数（0 = 不限）。次数越多看得越细，也越慢。"))
                    }
                    Section {
                        TextEditor(text: $prompt)
                            .font(.system(size: 12, design: .monospaced))
                            .frame(minHeight: 260)
                            .scrollContentBackground(.hidden)
                    } header: {
                        Text("导演 Prompt")
                    } footer: {
                        HStack {
                            Text("占位符 {aspect}、{target}、{style} 会在每次请求时自动替换。vlog / 口播的类型规则会追加在后面，冲突时以类型规则为准。")
                                .font(Theme.caption).foregroundStyle(Theme.text3)
                            Spacer()
                            Button("恢复默认") { Task { await resetPrompt() } }.disabled(promptIsDefault)
                        }
                    }
                }
                .formStyle(.grouped)
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            Divider()
            HStack {
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("保存") { Task { await save() } }
                    .buttonStyle(.primary).keyboardShortcut("s").disabled(!loaded || saving)
            }
            .padding(14)
        }
        .frame(width: 640, height: 720)
        .task { await load() }
    }

    private func hint(_ s: String) -> some View {
        Text(s).font(Theme.caption).foregroundStyle(Theme.text3).fixedSize(horizontal: false, vertical: true)
    }

    private func load() async {
        do {
            async let p = app.api.cutPrompt()
            async let s = app.api.settings()
            let (pr, st) = try await (p, s)
            prompt = pr.prompt; promptIsDefault = pr.is_default; prefs = st.prefs
            loaded = true
        } catch {
            app.report(error, String(localized: "读取导演设置失败"))
            dismiss()
        }
    }

    private func resetPrompt() async {
        do {
            let r = try await app.api.resetCutPrompt()
            prompt = r.prompt; promptIsDefault = r.is_default
        } catch { app.report(error, String(localized: "恢复默认 prompt 失败")) }
    }

    private func save() async {
        saving = true
        defer { saving = false }
        do {
            let r = try await app.api.setCutPrompt(prompt)
            promptIsDefault = r.is_default
            try await app.api.putSettings([
                "cut_director_mode": prefs.cut_director_mode,
                "cut_max_tool_rounds": prefs.cut_max_tool_rounds,
                "cut_critic_enabled": prefs.cut_critic_enabled,
                "cut_timeline_order": prefs.cut_timeline_order,
                "cut_vision_budget": prefs.cut_vision_budget,
                "cut_lean_token_budget": prefs.cut_lean_token_budget,
                "cut_staged_token_budget": prefs.cut_staged_token_budget,
            ])
            app.notify(.success, String(localized: "导演设置已保存"))
            dismiss()
        } catch { app.report(error, String(localized: "保存导演设置失败")) }
    }
}
