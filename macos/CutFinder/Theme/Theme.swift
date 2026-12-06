import SwiftUI

extension Color {
    /// `Color(hex: 0x3B6EF5)`
    nonisolated init(hex: UInt32, alpha: Double = 1) {
        self.init(.sRGB,
                  red: Double((hex >> 16) & 0xFF) / 255,
                  green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255,
                  opacity: alpha)
    }
}

/// 浅色主题 Design Tokens。所有颜色/圆角/字体都从这里取，View 里不写死。
enum Theme {
    // 背景
    static let railBG = Color(hex: 0xF1F2F5)
    static let panelBG = Color(hex: 0xFAFAFB)
    static let mainBG = Color(hex: 0xFFFFFF)
    static let card = Color(hex: 0xFFFFFF)
    static let cardBorder = Color(hex: 0xE6E7EB)
    static let fieldBG = Color(hex: 0xF4F5F7)
    static let hover = Color(hex: 0xF0F1F4)
    static let selectedBG = Color(hex: 0xEEF3FF)
    static let divider = Color(hex: 0xE8E9ED)

    // 文字
    static let text = Color(hex: 0x18181B)
    static let text2 = Color(hex: 0x6B6B76)
    static let text3 = Color(hex: 0xA1A1AA)

    // 主色
    static let accent = Color(hex: 0x3B6EF5)
    static let accentHover = Color(hex: 0x2F5BD6)
    static let accentPressed = Color(hex: 0x284FC0)
    static let accentLight = Color(hex: 0xEEF3FF)

    // 素材类型
    static let rollA = Color(hex: 0x3B6EF5)
    static let rollB = Color(hex: 0x0D9488)
    static let rollPhoto = Color(hex: 0x8B5CF6)
    static let thumbBG = Color(hex: 0xEDEEF2)

    static let success = Color(hex: 0x16A34A)
    static let warning = Color(hex: 0xD97706)
    static let error = Color(hex: 0xDC2626)

    // 圆角
    static let rSmall: CGFloat = 8
    static let rMedium: CGFloat = 12
    static let rLarge: CGFloat = 16

    // 尺寸
    static let railWidth: CGFloat = 78   // 需容纳红绿灯按钮（约 70pt），否则绿灯会压到分隔线
    static let sidebarWidth: CGFloat = 240
    static let inspectorWidth: CGFloat = 400
    static let iconSize: CGFloat = 18

    // 字体
    static func mono(_ size: CGFloat = 12) -> Font { .system(size: size, design: .monospaced) }
    static let title = Font.system(size: 15, weight: .semibold)
    static let body = Font.system(size: 13)
    static let caption = Font.system(size: 11)

    static let animation = Animation.easeInOut(duration: 0.2)
}

// MARK: - 卡片样式

struct CardStyle: ViewModifier {
    var radius: CGFloat = Theme.rMedium
    var composer = false
    func body(content: Content) -> some View {
        content
            .background(Theme.card, in: RoundedRectangle(cornerRadius: radius))
            .overlay(RoundedRectangle(cornerRadius: radius).strokeBorder(Theme.cardBorder, lineWidth: 1))
            .shadow(color: Color(hex: 0x101828, alpha: composer ? 0.08 : 0.05),
                    radius: composer ? 8 : 1, x: 0, y: composer ? 4 : 1)
    }
}

extension View {
    func card(radius: CGFloat = Theme.rMedium, composer: Bool = false) -> some View {
        modifier(CardStyle(radius: radius, composer: composer))
    }
}

/// 主色按钮（悬停/按下三态）
struct PrimaryButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled
    @State private var hovering = false
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 14).padding(.vertical, 8)
            .background(
                RoundedRectangle(cornerRadius: Theme.rSmall + 2)
                    .fill(!isEnabled ? Theme.text3 :
                            configuration.isPressed ? Theme.accentPressed :
                            hovering ? Theme.accentHover : Theme.accent)
            )
            .onHover { hovering = $0 }
            .contentShape(Rectangle())
    }
}

/// 轻量图标/文字按钮
struct GhostButtonStyle: ButtonStyle {
    var active = false
    @State private var hovering = false
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12))
            .foregroundStyle(active ? Theme.accent : Theme.text2)
            .padding(.horizontal, 8).padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: Theme.rSmall)
                .fill(active ? Theme.accentLight : (hovering || configuration.isPressed) ? Theme.hover : .clear))
            .onHover { hovering = $0 }
            .contentShape(Rectangle())
    }
}

extension ButtonStyle where Self == PrimaryButtonStyle { static var primary: PrimaryButtonStyle { .init() } }
extension ButtonStyle where Self == GhostButtonStyle {
    static var ghost: GhostButtonStyle { .init() }
    static func ghost(active: Bool) -> GhostButtonStyle { .init(active: active) }
}
