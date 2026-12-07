import SwiftUI

/// Filters | thumbnail wall grouped by shooting day | clip inspector.
struct LibraryView: View {
    @Environment(AppState.self) private var app

    var body: some View {
        HStack(spacing: 0) {
            if app.showFilters {
                FilterSidebar()
                    .frame(width: Theme.sidebarWidth)
                    .transition(.move(edge: .leading).combined(with: .opacity))
                Rectangle().fill(Theme.divider).frame(width: 1)
            }
            VStack(spacing: 0) {
                LibraryToolbar()
                Rectangle().fill(Theme.divider).frame(height: 1)
                ClipGrid()
                if let job = app.activeJob { ActivityStrip(job: job) }
            }
            .frame(minWidth: 480, maxWidth: .infinity)
            if let id = app.selectedClipID {
                Rectangle().fill(Theme.divider).frame(width: 1)
                ClipInspector(clipID: id)
                    .id(id)
                    .frame(width: Theme.inspectorWidth)
                    .transition(.move(edge: .trailing).combined(with: .opacity))
            }
        }
        .animation(Theme.animation, value: app.showFilters)
        .animation(Theme.animation, value: app.selectedClipID == nil)
    }
}

private struct LibraryToolbar: View {
    @Environment(AppState.self) private var app
    @FocusState private var searchFocused: Bool

    var body: some View {
        @Bindable var app = app
        let groups = app.dayGroups
        let allCollapsed = !groups.isEmpty && groups.allSatisfy { app.collapsedDays.contains($0.day) }
        HStack(spacing: 10) {
            if !app.showFilters {
                IconButton(icon: "sidebar.left", help: String(localized: "显示筛选栏  ⌘\\")) {
                    withAnimation(Theme.animation) { app.showFilters = true }
                }
            }
            SearchField(text: $app.searchText, placeholder: String(localized: "搜索文件名、简介、标签"), focused: $searchFocused)
                .frame(maxWidth: 360)
                .background(Button("") { searchFocused = true }.keyboardShortcut("f", modifiers: .command).hidden())
            Text("\(app.visibleClips.count) 条").font(Theme.caption).foregroundStyle(Theme.text3)
            Spacer()
            Button {
                app.collapsedDays = allCollapsed ? [] : Set(groups.map(\.day))
            } label: {
                Label(allCollapsed ? "全部展开" : "全部折叠", systemImage: allCollapsed ? "chevron.down" : "chevron.up")
            }
            .buttonStyle(.ghost)
            Picker("", selection: $app.sort) {
                Text("最新在前").tag(SortOrder.newest)
                Text("最早在前").tag(SortOrder.oldest)
            }
            .labelsHidden().pickerStyle(.menu).fixedSize()
            Button {
                app.scan()
            } label: {
                HStack(spacing: 5) {
                    if app.scanning { ProgressView().controlSize(.mini) } else { Image(systemName: "viewfinder") }
                    Text("扫描")
                }
            }
            .buttonStyle(.primary)
            .disabled(app.scanning)
            .help("扫描源文件夹中的新素材  ⌘R")
        }
        .padding(.horizontal, 16).frame(height: 52)
    }
}

private struct ClipGrid: View {
    @Environment(AppState.self) private var app
    private let columns = [GridItem(.adaptive(minimum: 210, maximum: 320), spacing: 14)]

    var body: some View {
        let groups = app.dayGroups
        if !app.clipsLoaded {
            ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if app.clips.isEmpty {
            EmptyStateView(icon: "film.stack", title: String(localized: "素材库还是空的"),
                           detail: String(localized: "在设置中添加源文件夹，然后点「扫描」。原始文件只读，CutFinder 只整理副本。"))
                .overlay(alignment: .bottom) {
                    Button("打开设置") { app.settingsRequest += 1 }.buttonStyle(.primary).padding(.bottom, 120)
                }
        } else if groups.isEmpty {
            EmptyStateView(icon: "line.3.horizontal.decrease.circle", title: String(localized: "没有符合条件的素材"), detail: String(localized: "试试清除筛选或修改搜索词。"))
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 18, pinnedViews: .sectionHeaders) {
                    ForEach(groups, id: \.day) { g in
                        Section {
                            if !app.collapsedDays.contains(g.day) {
                                LazyVGrid(columns: columns, spacing: 14) {
                                    ForEach(g.clips) { c in ClipCard(clip: c) }
                                }
                            }
                        } header: {
                            DayHeader(day: g.day, clips: g.clips)
                        }
                    }
                }
                .padding(16)
            }
            .background(Theme.mainBG)
        }
    }
}

private struct DayHeader: View {
    @Environment(AppState.self) private var app
    let day: String
    let clips: [ClipSummary]

    /// `<library>/<date>` derived from a library copy (`…/<date>/<A-roll|B-roll>/<file>`).
    private var folder: String? {
        clips.lazy.compactMap(\.library_path).first.map {
            (($0 as NSString).deletingLastPathComponent as NSString).deletingLastPathComponent
        }
    }

    var body: some View {
        let collapsed = app.collapsedDays.contains(day)
        HStack(spacing: 8) {
            Button {
                withAnimation(Theme.animation) {
                    if collapsed { app.collapsedDays.remove(day) } else { app.collapsedDays.insert(day) }
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .semibold))
                        .rotationEffect(.degrees(collapsed ? -90 : 0))
                        .foregroundStyle(Theme.text3)
                    Text(Fmt.day(day)).font(.system(size: 14, weight: .semibold)).foregroundStyle(Theme.text)
                    Text("\(clips.count)").font(Theme.caption).foregroundStyle(Theme.text3)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if let folder {
                IconButton(icon: "folder", help: String(localized: "在 Finder 中打开这一天的文件夹"), size: 22) { app.open(folder) }
            }
            Spacer()
        }
        .padding(.vertical, 6).padding(.horizontal, 8)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: Theme.rSmall))
        .fixedSize(horizontal: true, vertical: false)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// Progress of the running background job, under the grid.
struct ActivityStrip: View {
    @Environment(AppState.self) private var app
    let job: JobItem

    var body: some View {
        HStack(spacing: 10) {
            ProgressView().controlSize(.small)
            Text("\(job.kindLabel) · \(job.statusLabel)").font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text)
            if job.total > 0 {
                ProgressBar(value: job.progress, color: Theme.accent).frame(width: 180)
                Text("\(job.done)/\(job.total)").font(Theme.mono(11)).foregroundStyle(Theme.text2)
            }
            if job.failed > 0 { Text("失败 \(job.failed)").font(Theme.caption).foregroundStyle(Theme.error) }
            Spacer()
            Button("查看任务队列") { app.tab = .jobs }.buttonStyle(.ghost)
        }
        .padding(.horizontal, 16).frame(height: 38)
        .background(Theme.panelBG)
        .overlay(alignment: .top) { Rectangle().fill(Theme.divider).frame(height: 1) }
    }
}
