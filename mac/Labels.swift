import Cocoa

/// Gemini 界面文字在当前语言下的写法。
/// 直接读 Gemini 安装包自带的翻译，而不在代码里抄一份：各种语言都能认，Gemini 改了措辞也会跟着变。
/// 代码里统一写英文原文。读不到翻译时退回英文原文本身。
final class Labels {
    static let current: Labels = {
        guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: Gemini.bundle), let app = Bundle(url: url) else { return Labels([]) }
        // Gemini 单独设置了语言时，“运行命令”之类的授权框实测仍跟随系统语言，同一个窗口里会混用两种，所以两边都读。
        let own = CFPreferencesCopyAppValue("AppleLanguages" as CFString, Gemini.bundle as CFString) as? [String] ?? []
        return Labels(app, [own, Locale.preferredLanguages].compactMap {
            $0.isEmpty ? nil : Bundle.preferredLocalizations(from: app.localizations, forPreferences: $0).first
        })
    }()

    private let tables: [[String: String]]
    /// 英文原文 → 使用它的条目。同一句英文在不同位置可能有不同译法，全部收下。
    private var keys: [String: [String]] = [:]
    /// 等待回答时每轮要比对上百个控件，查过的记下来。
    private var found: [[String]: Set<String>] = [:]

    /// 只读用得到的语言和英文：全部 100 种要将近 3 秒，而且有些控件不跟随界面语言，仍是英文。
    /// 英文必须排第一，其他语言靠它的条目名对应。重复的语言结果相同，只是多读一次，所以去掉。
    convenience init(_ app: Bundle, _ languages: [String]) {
        self.init((["en"] + Set(languages).subtracting(["en"])).compactMap { name in
            app.url(forResource: "App", withExtension: "strings", subdirectory: nil, localization: name)
                .flatMap { NSDictionary(contentsOf: $0) as? [String: Any] }?.compactMapValues { $0 as? String }
        })
    }
    private init(_ tables: [[String: String]]) {
        self.tables = tables
        for (key, text) in tables.first ?? [:] { keys[Self.plain(text), default: []].append(key) }
    }

    /// 忽略大小写、弯引号，以及系统给插入的名称加上的不可见方向控制符。
    static func plain(_ s: String) -> String {
        s.filter { !"\u{2066}\u{2067}\u{2068}\u{2069}\u{200E}\u{200F}".contains($0) }.replacingOccurrences(of: "’", with: "'")
            .trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }
    /// 这些英文原文的所有写法，已经过 plain 处理。
    func all(_ english: [String]) -> Set<String> {
        if let known = found[english] { return known }
        let translated = english.flatMap { keys[Self.plain($0)] ?? [] }.flatMap { k in tables.compactMap { $0[k] } }
        let result = Set((english + translated).map(Self.plain))
        found[english] = result
        return result
    }
}
/// text 是否就是其中某句界面文字。
func isLabel(_ text: String, _ english: String...) -> Bool { !text.isEmpty && Labels.current.all(english).contains(Labels.plain(text)) }
/// text 里是否包含其中某句界面文字。
func hasLabel(_ text: String, _ english: String...) -> Bool {
    let text = Labels.plain(text)
    return Labels.current.all(english).contains { !$0.isEmpty && text.contains($0) }
}
