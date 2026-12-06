import SwiftUI

struct IconRail: View {
    @Environment(AppState.self) private var app

    var body: some View {
        VStack(spacing: 6) {
            Spacer().frame(height: 34)  // traffic lights
            Logo().padding(.bottom, 10)

            ForEach(NavTab.allCases) { t in
                RailButton(icon: t.icon, active: app.tab == t, help: "\(t.title)  ⌘\(t.rawValue)") { app.tab = t }
                    .overlay(alignment: .topTrailing) {
                        if t == .jobs, app.activeJob != nil {
                            Circle().fill(Theme.accent).frame(width: 7, height: 7).offset(x: -6, y: 6)
                        }
                    }
            }

            Spacer()

            ZStack(alignment: .bottom) {
                Image(systemName: "cpu")
                    .font(.system(size: Theme.iconSize))
                    .foregroundStyle(Theme.text2)
                    .frame(width: 40, height: 40)
                Capsule().fill(statusColor).frame(width: 16, height: 3).offset(y: -3)
            }
            .help("本地服务：\(app.backend.status.label)  (端口 \(app.backend.port))")

            SettingsLink {
                Image(systemName: "gearshape")
                    .font(.system(size: Theme.iconSize))
                    .foregroundStyle(Theme.text2)
                    .frame(width: 40, height: 40)
            }
            .buttonStyle(.plain)
            .help("设置  ⌘,")
            .padding(.bottom, 12)
        }
        .frame(width: Theme.railWidth)
        .frame(maxHeight: .infinity)
        .background(Theme.railBG)
    }

    private var statusColor: Color {
        switch app.backend.status {
        case .ready: Theme.success
        case .starting, .provisioning: Theme.warning
        case .error: Theme.error
        case .stopped: Theme.text3
        }
    }
}

struct RailButton: View {
    let icon: String
    let active: Bool
    let help: String
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: Theme.iconSize))
                .foregroundStyle(active ? Theme.accent : Theme.text2)
                .frame(width: 40, height: 40)
                .background(RoundedRectangle(cornerRadius: 10).fill(active ? Theme.card : hovering ? Theme.hover : .clear)
                    .shadow(color: .black.opacity(active ? 0.06 : 0), radius: 2, y: 1))
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .help(help)
    }
}

/// Brand mark from the app icon.
struct Logo: View {
    var body: some View {
        Image(nsImage: NSImage(named: "AppIcon") ?? NSApp.applicationIconImage)  // asset catalog: not the stale LaunchServices cache
            .resizable()
            .interpolation(.high)
            .frame(width: 50, height: 50)  // icon art has macOS-standard ~10% inset
    }
}
