import Cocoa

private func pause(_ s: Double) { Thread.sleep(forTimeInterval: s) }
private var now: Double { ProcessInfo.processInfo.systemUptime }
private func until(_ message: String, seconds: Double = 5, _ ok: () -> Bool) throws {
    let end = now + seconds
    repeat {
        if ok() { return }
        pause(0.15)
    } while now < end
    throw Failure(message)
}

private typealias AX = AXUIElement
private extension AXUIElement {
    func attr(_ key: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(self, key as CFString, &value) == .success else { return nil }
        return value
    }
    func str(_ key: String) -> String { attr(key) as? String ?? "" }
    func element(_ key: String) -> AX? {
        guard let ref = attr(key), CFGetTypeID(ref) == AXUIElementGetTypeID() else { return nil }
        return (ref as! AX)
    }
    var pid: pid_t { var pid: pid_t = 0; AXUIElementGetPid(self, &pid); return pid }
    var role: String { str("AXRole") }
    var label: String { str("AXDescription") }
    var id: String { str("AXIdentifier") }
    var value: String { str("AXValue") }
    var children: [AX] { attr("AXChildren") as? [AX] ?? [] }
    /// 返回码不可信：实测 Gemini 会在操作成功时返回失败，原生菜单也可能直到关闭才返回。
    /// 因此不返回结果，调用处一律用界面是否变成预期状态来判断。
    func press() { AXUIElementPerformAction(self, "AXPress" as CFString) }
    // 不读取侧栏历史。消息行单独按需展开，避免长对话每次轮询都访问所有正文。
    func tree(skip: Set<String> = ["AXOutline","AXScrollBar","AXRow","AXMenu"], depth: Int = 16) -> [AX] {
        var result = [self]
        if depth > 0 && !skip.contains(role) {
            for c in children { result += c.tree(skip: skip, depth: depth-1) }
        }
        return result
    }
}
private func bringToFront(_ pid: pid_t) {
    AXUIElementSetAttributeValue(AXUIElementCreateApplication(pid), "AXFrontmost" as CFString, kCFBooleanTrue)
}
/// 启动、重开窗口和弹出删除确认框时，Gemini 会自己跳到前台，没有选项能关掉。
/// 这里在操作期间盯着前台，一跳出来就切回用户刚才的应用，不等操作做完：后续点击在后台同样有效。
/// 要用单独线程，因为主线程正阻塞在读写界面上。
private final class FocusGuard {
    private let lock = NSLock(), finished = DispatchSemaphore(value: 0)
    private var running = true, yielding = false
    /// Gemini 原本就在前台时不干预。
    init?() {
        guard let first = NSWorkspace.shared.frontmostApplication, first.bundleIdentifier != Gemini.bundle else { return nil }
        Thread { [self] in
            var previous = first.processIdentifier, gemini: pid_t?
            while lock.withLock({ running }) {
                // 启动过程中进程才出现，所以每轮补查。
                gemini = gemini ?? NSRunningApplication.runningApplications(withBundleIdentifier: Gemini.bundle).first?.processIdentifier
                if let gemini, Self.isFront(gemini) {
                    if !lock.withLock({ yielding }) { bringToFront(previous) }
                } else if !Self.isFront(previous) {
                    // 用户中途换了应用，之后就切回最新的那个。
                    let apps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
                    previous = apps.first { $0.processIdentifier != gemini && Self.isFront($0.processIdentifier) }?.processIdentifier ?? previous
                }
                usleep(10_000)
            }
            if let gemini, Self.isFront(gemini) { bringToFront(previous) }
            finished.signal()
        }.start()
    }
    /// 后台操作没有响应、确实需要 Gemini 到前台时调用，直到 stop 才切回。
    func yield() { lock.withLock { yielding = true } }
    func stop() { lock.withLock { running = false }; finished.wait() }

    /// 逐个应用问是否在前台。NSWorkspace 的前台应用要靠 RunLoop 刷新，在这里会过期；
    /// 系统级的 AXFocusedApplication 实测取不到值。
    private static func isFront(_ pid: pid_t) -> Bool {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.2)
        return app.attr("AXFrontmost") as? Bool == true
    }
}
private struct Page {
    let buttons: [AX], rows: [AX], editors: [AX]
    init(_ window: AX) {
        var b = [AX](), r = [AX](), e = [AX]()
        for node in window.tree() {
            switch node.role {
            case "AXButton": b.append(node)
            case "AXRow": r.append(node)
            case "AXTextArea": e.append(node)
            default: break
            }
        }
        buttons = b; rows = r; editors = e
    }
    func button(_ id: String) -> AX? { buttons.first { $0.id == id } }
    func named(_ labels: String...) -> AX? { buttons.first { labels.contains($0.label) } }
    var editor: AX? { editors.count == 1 ? editors.first : nil }
    var stop: AX? { button("stop_button") ?? named("Stop response","停止回答") }
    var busy: Bool { stop != nil }
    var temporary: Bool {
        let help = button("tempChat_button")?.str("AXHelp") ?? ""
        let hint = editor?.label ?? ""
        return help.contains("Exit temporary") || help.contains("退出临时") ||
            hint.localizedCaseInsensitiveContains("temporary chat") || hint.contains("临时对话")
    }
    var task: Bool { ["Assign a task","分配任务"].contains(editor?.label ?? "") }
    /// 已经开始的任务，输入框提示会从“分配任务”变成“接下来做什么”。
    var agent: Bool { task || ["What’s next?","接下来做什么？"].contains(editor?.label ?? "") }
    var removeFolder: AX? { buttons.first { ["Remove this selection","移除此选择"].contains($0.str("AXHelp")) } }
    func selectedFolder(_ name: String) -> Bool {
        // 文件夹与侧栏按钮可能同名，同时核对选择标签、移除按钮及默认入口。
        let chips = buttons.filter { $0.label == name && $0.str("AXHelp") == name }
        return chips.count == 1 && removeFolder != nil && named("Folders","文件夹") == nil
    }
    var fresh: Bool { rows.isEmpty && editor != nil && button("chat-input-mode-ask") != nil }
    func checkEmpty(allowBusy: Bool = false) throws {
        guard allowBusy || !busy else { throw Failure("Gemini 正在回答。可稍后再试，或用 gsa --stop 停止它") }
        guard let box = editor, let text = box.attr("AXValue") as? String, text.isEmpty,
              button("send_button") == nil else { throw Failure("找不到唯一的空输入框，或已有草稿，请先检查 Gemini") }
    }
}

struct Reply { let question: String, answer: String, temporary: Bool, chat: String? }
/// 已发出但还没取回结果的任务，每个对话一份。提问一送达就写，因此等授权、超时、
/// 或 gsa 被调用方杀掉之后，另一次进程调用都能按对话 ID 找回它。
struct Job: Codable {
    let question: String, chat: String, folders: [String], cleanup: Bool, save: Bool
    private static let folder = stateFolder.appendingPathComponent("tasks")
    private static func file(_ id: String) -> URL { folder.appendingPathComponent(id + ".json") }
    func store() {
        do {
            try FileManager.default.createDirectory(at: Self.folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try JSONEncoder().encode(self).write(to: Self.file(chat), options: .atomic)
        } catch { log("[任务记录保存失败，之后无法用 --resume 取回：\(error)]") }
    }
    /// 不指定 ID 时取最近的一个。
    static func load(_ id: String?) -> Job? {
        let key = URLResourceKey.contentModificationDateKey
        func date(_ u: URL) -> Date { (try? u.resourceValues(forKeys: [key]))?.contentModificationDate ?? .distantPast }
        let files = (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: [key])) ?? []
        guard let url = id.map(file) ?? files.max(by: { date($0) < date($1) }), let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(Job.self, from: data)
    }
    /// 等授权和仍在运行的留着记录，其他失败已经没有结果可取。
    func settle(_ error: Error) { if ![3, 4].contains((error as? Failure)?.code) { Self.clear(chat) } }
    static func clear(_ id: String) { try? FileManager.default.removeItem(at: file(id)) }
}

final class Gemini {
    static let bundle = "com.google.GeminiMacOS"
    private let root: AX
    private let window: AX
    private let wasHidden: Bool
    private var focus: FocusGuard?
    private var page: Page { Page(window) }

    static func doctor() throws {
        if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) {
            let version = Bundle(url: url)?.infoDictionary?["CFBundleShortVersionString"] as? String ?? "?"
            print("Gemini \(version) · \(url.path)")
        }
        print("辅助功能：\(AXIsProcessTrusted() ? "已授权" : "未授权")")
        let g = try Gemini(launch: false)
        let p = g.page
        print("输入框：\(p.editor != nil ? "可用" : "不可用")，正在回答：\(p.busy)")
        print("模式：\(p.button("tab_stop_model_selector")?.label ?? "未知")")
        if p.editor == nil { throw Failure("请打开 Gemini 主聊天窗口") }
    }

    /// 锁屏时系统不提供任何应用的窗口内容，和窗口关闭、未登录看起来一样，需要单独判断。
    private static var locked: Bool {
        (CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"] as? Bool == true
    }

    init(launch: Bool = true) throws {
        guard AXIsProcessTrusted() else { throw Failure("在系统设置 → 隐私与安全性 → 辅助功能中允许当前终端或宿主应用，再重试") }
        guard !Self.locked else { throw Failure("Mac 已锁屏，无法操作 Gemini。请解锁后重试，本次没有执行任何操作") }
        func find() -> (app: AX, windows: [AX])? {
            guard let running = NSRunningApplication.runningApplications(withBundleIdentifier: Self.bundle).first else { return nil }
            let ax = AXUIElementCreateApplication(running.processIdentifier)
            AXUIElementSetMessagingTimeout(ax, 1)
            return (ax, (ax.attr("AXWindows") as? [AX] ?? []).filter { $0.str("AXSubrole") == "AXStandardWindow" && $0.str("AXTitle").hasPrefix("Gemini") })
        }
        var found = find()
        if launch && found?.windows.isEmpty ?? true {
            // open -g 在后台启动应用，已运行但窗口关了则重新打开窗口。
            // NSWorkspace 的同类接口靠回调返回结果，在没有事件循环的命令行里不方便。
            let focus = FocusGuard()
            defer { focus?.stop() }
            let open = Process()
            open.executableURL = URL(fileURLWithPath: "/usr/bin/open")
            open.arguments = ["-g", "-b", Self.bundle]
            open.standardError = FileHandle.nullDevice
            try open.run(); open.waitUntilExit()
            guard open.terminationStatus == 0 else { throw Failure("没有找到 Gemini 桌面客户端，请先安装并登录") }
            log("[已在后台打开 Gemini]")
            try until("Gemini 已启动，但没有出现主聊天窗口。请确认已登录", seconds: 30) {
                RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.05))
                found = find()
                return found?.windows.first.map { Page($0).editor != nil } ?? false
            }
            // Gemini 的激活可能晚于窗口出现，多盯一会儿。
            if focus != nil { pause(1.5) }
        }
        guard let (ax, windows) = found else { throw Failure("Gemini 没有运行") }
        root = ax
        guard windows.count == 1 else { throw Failure("请保持一个 Gemini 主聊天窗口打开（当前 \(windows.count) 个）") }
        window = windows[0]
        // 隐藏（⌘H）的应用不渲染回答，也打不开菜单。运行期间显示窗口但不激活，结束后藏回去。
        // 被遮挡或最小化时不受影响，无需处理。
        wasHidden = ax.attr("AXHidden") as? Bool == true
        if wasHidden { AXUIElementSetAttributeValue(ax, "AXHidden" as CFString, kCFBooleanFalse); pause(0.5) }
    }
    deinit { if wasHidden { AXUIElementSetAttributeValue(root, "AXHidden" as CFString, kCFBooleanTrue) } }

    /// 切换界面状态：点击后核对，没生效就重新取按钮再点。界面刷新后旧引用会失效，重试才有意义。
    /// 只用于可以重复的操作。发送提问和确认删除只点一次，不走这里。
    private func reach(_ message: String, _ done: () -> Bool, pressing button: () -> AX?) throws {
        for _ in 0..<3 where !done() {
            button()?.press()
            try? until("", seconds: 2.5, done)
        }
        guard done() else { throw Failure(message) }
    }

    /// 操作期间不让 Gemini 留在前台。
    private func keepingFocus<T>(_ body: () throws -> T) rethrows -> T {
        focus = FocusGuard()
        defer { focus?.stop(); focus = nil }
        return try body()
    }

    /// 菜单先在后台打开，不打断用户。实测都能打开，个别情况不响应时才切到前台再试一次。
    private func open(_ button: AX, _ message: String, shown: () -> Bool) throws {
        if shown() { return }
        button.press()
        do { try until(message, seconds: 3, shown) } catch {
            focus?.yield()
            // 新系统会拒绝后台进程用 activate 抢占焦点，所以设置辅助功能属性。
            AXUIElementSetAttributeValue(root, "AXFrontmost" as CFString, kCFBooleanTrue)
            pause(0.4)
            if !shown() { button.press() }
            try until(message, shown)
        }
    }

    func models(_ target: String?) throws -> [String] { try keepingFocus { try pickModel(target) } }

    private func pickModel(_ target: String?) throws -> [String] {
        guard let selector = page.button("tab_stop_model_selector") else { throw Failure("未找到模型选择器") }
        func normalized(_ name: String) -> String {
            let n = name.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            return ["氦":"helium", "自动":"auto"][n] ?? n
        }
        func parts(_ s: String) -> [String] { s.components(separatedBy: CharacterSet(charactersIn: ",，")).map(normalized) }
        if let name = target, parts(selector.label).first == normalized(name) { return [name] }
        // 空白页的弹窗嵌在选择器里，有消息时它会移到同级。
        func popup() -> AX? {
            window.tree().first { node in
                node.role == "AXPopover" && node.tree().contains {
                    $0.role == "AXButton" && parts($0.label).count > 1
                }
            }
        }
        try open(selector, "未找到 Gemini 模型菜单") { popup() != nil }
        defer {
            if popup() != nil {
                selector.press()
                pause(0.35)
            }
        }
        // Auto 放在描述开头，其余模型在末尾。排除同菜单内的思考级别等设置。
        let choices = popup()?.tree().filter { $0.role == "AXButton" && parts($0.label).count > 1 } ?? []
        let names = choices.map { button -> String in
            let items = button.label.components(separatedBy: CharacterSet(charactersIn: ",，"))
            return (normalized(items[0]) == "auto" ? items[0] : items.last!).trimmingCharacters(in: .whitespaces)
        }
        guard !names.isEmpty else { throw Failure("模型菜单为空") }
        if let name = target {
            let matches = zip(choices, names).filter { normalized($0.1) == normalized(name) }
            guard matches.count == 1 else { throw Failure("模型不可用。可选 \(names.joined(separator: ", "))") }
            matches[0].0.press()
            try until("未能确认模型切换") { parts(self.page.button("tab_stop_model_selector")?.label ?? "").first == normalized(name) }
        }
        return names
    }

    /// 选择任务能访问的文件夹，返回名称。只有路径时选已关联文件夹里能覆盖它们的最小一个。
    /// 都没关联时返回 nil：路径已写在提问里，Gemini 会请求访问，再由 waitForReply 允许。
    /// 不走菜单里的“添加新文件夹”，那会弹出系统文件面板，必须到前台操作。
    private func selectFolder(_ o: Options) throws -> String? {
        guard let folders = page.named("Folders","文件夹") else { throw Failure("找不到文件夹按钮") }
        // 文件夹列表是 AppKit 弹出菜单，可能只挂在焦点元素的祖先上。
        AXUIElementSetMessagingTimeout(folders, 0.2)
        var listRef: AX?
        try open(folders, "未显示文件夹菜单") {
            var el = self.root.element("AXFocusedUIElement")
            for _ in 0..<6 {
                if el?.role == "AXMenu" { listRef = el; return true }
                el = el?.element("AXParent")
            }
            listRef = self.window.tree().first { $0.role == "AXMenu" }
            return listRef != nil
        }
        guard let list = listRef else { throw Failure("文件夹菜单已关闭") }
        defer { _ = AXUIElementPerformAction(list, "AXCancel" as CFString) }
        let choices = list.tree(skip: ["AXScrollBar"]).filter {
            $0.role == "AXMenuItem" && ($0.value.hasPrefix("~") || $0.value.hasPrefix("/"))
        }.map { (item: $0, title: $0.str("AXTitle"), path: canonicalPath($0.value)) }
        let match: (item: AX, title: String, path: String)
        if let name = o.folder, o.folderPath == nil {
            let named = choices.filter { $0.title == name }
            guard named.count == 1 else {
                throw Failure("没有唯一的已关联文件夹叫 \(name)。可写完整路径，或从这些里选：\(choices.map(\.title).joined(separator: ", "))")
            }
            match = named[0]
        } else {
            let targets = o.attachments + [o.folderPath].compactMap { $0 }
            // 主目录含密钥等私人内容，除非调用方就是指定它，否则不因为覆盖面大而选中。
            let home = canonicalPath("~")
            let usable = choices.filter { c in
                (c.path != home || o.folderPath == home) && targets.allSatisfy { $0 == c.path || $0.hasPrefix(c.path + "/") }
            }
            guard let best = usable.max(by: { $0.path.count < $1.path.count }) else { return nil }
            match = best
        }
        match.item.press()
        try until("无法确认选中的文件夹") { self.page.selectedFolder(match.title) }
        log("[folder: \(match.path)]")
        return match.title
    }

    /// 返回选中的文件夹名称。
    private func prepare(_ o: Options) throws -> String? {
        var folder: String?
        // 离开正在执行的任务不会中断它，所以新建时不要求当前对话空闲。
        if let id = o.conversation {
            try openChat(id)
            // 历史消息分批加载，行数稳定后才能判断有没有新内容。
            var count = -1
            try until("对话 \(id) 没有加载出来") {
                let n = self.page.rows.count
                defer { count = n }
                return n > 0 && n == count
            }
            if !o.grants.isEmpty && !page.agent { throw Failure("对话 \(id) 是普通聊天，不能读取本地文件。请用 --new 新建任务") }
        }
        if o.new {
            try page.checkEmpty(allowBusy: true)
            if page.temporary && !page.rows.isEmpty { throw Failure("请先自行退出当前临时对话，以免丢失内容") }
            try reach("新对话未打开，请展开 Gemini 侧栏后重试", { self.page.fresh }) { self.page.named("New chat","发起新对话") }
            let toggle = o.task ? "chat-input-mode-assign" : "chat-input-mode-ask"
            try reach("聊天模式切换失败", { self.page.task == o.task }) { self.page.button(toggle) }
            // 客户端会记住上次的文件夹。先移除，避免任务带着无关的访问范围。
            if o.task {
                try reach("无法移除上次选择的文件夹", { self.page.removeFolder == nil && self.page.named("Folders","文件夹") != nil }) { self.page.removeFolder }
            }
            if o.folder != nil || !o.attachments.isEmpty {
                folder = try keepingFocus { try selectFolder(o) }
            }
            if o.temporary {
                try reach("临时对话不可用或未生效", { self.page.temporary }) { self.page.button("tempChat_button") }
            }
        }
        if let model = o.mode { _ = try models(model) }
        return folder
    }

    private static let chatPrefix = "sidebar.conversation."
    private struct Chat { let id: String, title: String, selected: Bool }

    /// 侧栏条目自带唯一 ID。标题会重复，还会随首轮回答改名，所以只按 ID 定位对话。
    /// 侧栏会回收屏幕外的行，引用很快失效，一轮往往读不全，对同一引用重试也没用。
    /// 因此每轮重新获取所有行，只补读还空着的行，直到每一行都有内容。
    /// complete 为假表示仍有行读不出来，此时“找不到某个 ID”不能当作它不存在。
    private func readChats() -> (list: [Chat], complete: Bool) {
        let prefix = Self.chatPrefix
        guard let outline = window.tree().first(where: { $0.role == "AXOutline" }) else { return ([], false) }
        var rows = [[Chat]?]()
        for attempt in 0..<15 {
            if attempt > 0 { pause(0.1) }
            let current = outline.attr("AXRows") as? [AX] ?? []
            // 行数变化说明列表正在增删，之前按位置读到的结果作废。
            if current.count != rows.count { rows = Array(repeating: nil, count: current.count) }
            for (i, row) in current.enumerated() where rows[i] == nil {
                let nodes = row.children.flatMap { $0.tree(skip: []) }
                guard nodes.contains(where: { ["AXButton","AXGroup","AXStaticText"].contains($0.role) }) else { continue }
                rows[i] = nodes.filter { $0.id.hasPrefix(prefix) }.map {
                    Chat(id: String($0.id.dropFirst(prefix.count)), title: $0.label,
                         selected: $0.attr("AXSelected") as? Bool == true)
                }
            }
            if !rows.isEmpty && rows.allSatisfy({ $0 != nil }) { return (rows.flatMap { $0 ?? [] }, true) }
        }
        return (rows.flatMap { $0 ?? [] }, false)
    }
    /// 找到即点。读完整张列表后再点，按钮引用往往已失效，点击会没有任何效果。
    private func pressChat(_ id: String) {
        guard let outline = window.tree().first(where: { $0.role == "AXOutline" }) else { return }
        for row in outline.attr("AXRows") as? [AX] ?? [] {
            for node in row.children.flatMap({ $0.tree(skip: []) }) where node.id == Self.chatPrefix + id {
                node.press()
                return
            }
        }
    }
    private var currentChat: String? {
        let ids = Set(readChats().list.filter(\.selected).map(\.id))
        return ids.count == 1 ? ids.first : nil
    }

    func chats() throws -> [String] {
        let (list, complete) = readChats()
        guard !list.isEmpty else { throw Failure("读不到对话列表，请展开 Gemini 侧栏") }
        if !complete { log("[部分对话未能读出，可重试]") }
        return list.map { "\($0.id)\t\($0.title)" }
    }

    private func openChat(_ id: String) throws {
        if currentChat != id {
            // 离开正在执行的任务不会中断它，但草稿和临时对话会丢。
            try page.checkEmpty(allowBusy: true)
            if page.temporary && !page.rows.isEmpty { throw Failure("请先自行退出当前临时对话，以免丢失内容") }
        }
        // 切换对话可以安全重试。按钮返回值不可靠，以选中的 ID 为准。
        for _ in 0..<4 where currentChat != id {
            pressChat(id)
            try? until("", seconds: 2.5) { self.currentChat == id }
        }
        guard currentChat == id else { throw Failure("无法打开对话 \(id)") }
    }

    func delete(_ id: String) throws {
        guard readChats().list.contains(where: { $0.id == id }) else {
            throw Failure("侧栏里没有对话 \(id)，可用 gsa --chats 查看")
        }
        try openChat(id)
        try keepingFocus { try deleteCurrent(id) }
        // 列表重排时可能漏读，完整读取连续两次都没有该 ID 才算删除成功。
        var gone = 0
        try until("已点击删除，但无法确认对话已从列表消失，请到 Gemini 查看", seconds: 15) {
            let (list, complete) = self.readChats()
            gone = complete && !list.contains { $0.id == id } ? gone + 1 : 0
            return gone >= 2
        }
    }

    /// 只删当前打开的对话，点击确认前再核对一次 ID。任何一步对不上都取消，不删除。
    private func deleteCurrent(_ id: String) throws {
        let delete = ["Delete","删除"]
        func popups() -> [AX] { root.tree(skip: ["AXOutline","AXScrollBar","AXRow","AXMenuBar"], depth: 20) }
        func item() -> AX? {
            let found = popups().filter { $0.role == "AXMenuItem" && delete.contains($0.str("AXTitle")) }
            return found.count == 1 ? found.first : nil
        }
        func sheet() -> AX? { window.tree().first { $0.role == "AXSheet" } }
        guard sheet() == nil else { throw Failure("Gemini 有未处理的对话框，请先关闭") }
        guard let more = page.button("more_button") else { throw Failure("找不到对话的更多菜单") }
        AXUIElementSetMessagingTimeout(more, 0.4)
        try open(more, "未显示对话菜单") { item() != nil }
        guard currentChat == id, let choice = item() else {
            popups().filter { $0.role == "AXMenu" }.forEach { _ = AXUIElementPerformAction($0, "AXCancel" as CFString) }
            throw Failure("对话已切换，未删除")
        }
        choice.press()
        try until("未出现删除确认框") { sheet() != nil }
        // 应用里还有删除所选对话、删除定时任务等确认框，标题必须是删除单个对话。
        // 确认框刚弹出时文字可能还读不到，等一下再判断，始终对不上就取消。
        var nodes = [AX](), known = false
        try? until("", seconds: 3) {
            nodes = sheet()?.tree() ?? []
            known = nodes.contains { ["Delete this chat?","要删除此对话吗？"].contains($0.value) }
            return known
        }
        guard known, currentChat == id,
              let confirm = nodes.first(where: { $0.id == "action-button-1" && delete.contains($0.label) }) else {
            nodes.first { $0.id == "action-button-2" }?.press()
            throw Failure("删除确认框与目标对话不符，已取消")
        }
        // 实测确认按钮会在删除成功时返回失败码，这里不看返回值，由调用方核对列表。菜单项同理，看确认框是否出现。
        confirm.press()
        try until("删除确认框没有关闭，请到 Gemini 查看") { sheet() == nil }
    }

    /// 以提问 q 开头的最近一轮。signature 随界面内容变化，用来判断是否还有进展。
    private struct Turn { var matched = false, answer = "", request: Request?, stopped = false, signature = 0 }
    /// Gemini 在对话里弹出、等待选择的请求，包括授权和“没有备份，是否继续”之类的确认。
    /// allow 只指单次允许，“始终允许”会改长期设置，从不点击。
    private struct Request {
        let title: String, text: String, allow: AX?, deny: AX?
        init(_ box: AX) {
            let nodes = box.children, buttons = nodes.filter { $0.role == "AXButton" }
            // 系统会给插入的名称加上不可见的方向控制符，比较前去掉。
            func clean(_ s: String) -> String { s.filter { !"\u{2068}\u{2069}".contains($0) } }
            title = clean(box.label)
            text = clean(nodes.filter { $0.role == "AXStaticText" }.map(\.value).joined(separator: " "))
            allow = buttons.first { ["Allow","允许","Continue","继续"].contains($0.label) }
            deny = buttons.first { ["Cancel","取消","Stop","停止","Don’t allow","不允许"].contains($0.label) }
        }
        /// 是否只是请求访问这些文件夹之一。请求里只有名称没有路径，但提问已写明完整路径。
        func isAccess(to folders: [String]) -> Bool {
            folders.contains { title == "Allow access to \($0)?" || title == "要授予对“\($0)”的访问权限吗？" }
        }
    }

    /// 从最后一行往上找 q。任务进度、授权请求和用户提问都是标题，结构上难以区分，
    /// 所以只认与 q 完全一致的标题，其余视为本轮进度。遇到第二条完整回答说明已越过本轮。
    private func latest(_ q: String, _ rows: [AX]) -> Turn {
        var turn = Turn(), answered = false, hash = Hasher()
        for row in rows.reversed() {
            let nodes = row.children.flatMap { $0.tree() }
            if nodes.contains(where: { $0.role == "AXHeading" && ($0.label == q || $0.value == q) }) {
                turn.matched = true
                break
            }
            if nodes.contains(where: { $0.id == "copy-button" && ["Copy response","复制回答"].contains($0.label) }) {
                if answered { break }
                answered = true
                // 富文本的外层描述包含代码块和表格，子控件只给出拆散的文本或占位符。
                let body = nodes.first { $0.str("AXSubrole") == "AXHostingView" }?.children ?? []
                turn.answer = body.compactMap { node -> String? in
                    let role = node.role
                    if role == "AXButton" && !node.id.contains("code-widget") { return nil }
                    guard ["AXButton","AXGroup","AXTextArea","AXStaticText"].contains(role) else { return nil }
                    let text = node.label.isEmpty ? node.value : node.label
                    return text.isEmpty ? nil : text
                }.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            } else if turn.request == nil, let box = nodes.first(where: { n in
                // 按钮文字随请求变化，有的还不跟随界面语言，ID 前缀是固定的。
                n.role == "AXGroup" && !n.label.isEmpty && n.children.contains { $0.role == "AXButton" && $0.id.hasPrefix("tab_stop_") }
            }) {
                turn.request = Request(box)
            }
            for node in nodes {
                let label = node.label, value = node.value
                hash.combine(label); hash.combine(value)
                if [label, value].contains(where: { ["You stopped this response","你已让系统停止回答"].contains($0) }) { turn.stopped = true }
            }
        }
        turn.signature = hash.finalize()
        return turn
    }

    func ask(_ q: String, _ o: Options) throws -> Reply {
        // 清理只针对本次新建的对话。先记下已有 ID，之后凡是发送前就存在的一律不删。
        let (list, complete) = readChats()
        let existing = Set(list.map(\.id))
        if o.cleanup && !o.temporary && !complete { throw Failure("自动清理需要完整读取对话列表，请展开 Gemini 侧栏后重试") }
        let folder = try prepare(o)
        let p = page
        try p.checkEmpty()
        guard let box = p.editor, (!o.new || p.rows.isEmpty) else { throw Failure("聊天窗口已变化") }
        let repeated = latest(q, p.rows).matched
        // 只写目标控件，不使用全局按键或剪贴板。回读全文一致后才发送。
        guard AXUIElementSetAttributeValue(box, "AXValue" as CFString, q as CFString) == .success else {
            throw Failure("无法写入 Gemini 输入框")
        }
        try until("未出现发送按钮，问题保留在输入框中") { self.page.button("send_button") != nil }
        let ready = page
        guard let send = ready.button("send_button"), let editor = ready.editor, CFEqual(box, editor),
              editor.value == q, !ready.busy, ready.rows.count == p.rows.count,
              latest(q, ready.rows).matched == repeated,
              !o.new || o.task == ready.task, !o.temporary || ready.temporary,
              folder.map({ ready.selectedFolder($0) }) ?? (!o.task || ready.removeFolder == nil) else {
            throw Failure("发送前内容或会话变化，已取消。请检查草稿")
        }
        let temporary = o.temporary || p.temporary, agent = ready.agent
        send.press()
        // 新对话进入侧栏可能晚于提问，所以每轮等待都试一次。读 ID 前后都核对提问，避免记成别的对话。
        var job: Job?
        func track() -> Bool {
            if temporary || job != nil { return true }
            guard let id = currentChat, !o.new || !existing.contains(id), latest(q, page.rows).matched else { return false }
            job = Job(question: q, chat: id, folders: o.grants, cleanup: o.cleanup, save: o.save)
            job?.store()
            log("[chat: \(id)]")
            return true
        }
        let answer: String
        do {
            answer = try waitForReply(q, timeout: o.timeout, agent: agent, repeatedRows: repeated ? p.rows.count : nil,
                                      allow: o.allow, folders: o.grants, chat: { job?.chat }, matched: { _ = track() })
        } catch {
            // 临时对话没有 ID，事后无法清理，留着还会挡住下一次调用。
            if o.temporary && o.cleanup && latest(q, page.rows).matched { _ = try? stop(); try? leaveTemporary() }
            if let job { job.settle(error) }
            throw error
        }
        try? until("") { track() }
        return Reply(question: q, answer: answer, temporary: temporary, chat: job?.chat)
    }

    /// 停止当前回答。返回是否真的停了一个。
    @discardableResult func stop() throws -> Bool {
        let p = page
        guard let button = p.stop else { return false }
        let hadDraft = p.editor?.value.isEmpty != true
        button.press()
        try until("Gemini 没有停止回答") { !self.page.busy }
        // 刚发出就停止时，客户端会把提问退回输入框，留着会被下一次调用当成用户草稿。
        // 停止前输入框为空才清，不动用户自己写的内容。
        if !hadDraft {
            try? until("", seconds: 1) { self.page.editor?.value.isEmpty == false }
            if let box = page.editor, !box.value.isEmpty { AXUIElementSetAttributeValue(box, "AXValue" as CFString, "" as CFString) }
        }
        return true
    }
    private func leaveTemporary() throws {
        guard page.temporary else { throw Failure("当前不是临时对话") }
        try reach("临时对话未退出", { self.page.fresh && !self.page.temporary }) { self.page.named("New chat","发起新对话") }
    }

    /// 找回之前的任务继续等结果。allow 不为空时先处理它停下来等的那个授权请求。
    func resume(_ job: Job, allow: Bool?, timeout: Double) throws -> Reply {
        let q = job.question
        try openChat(job.chat)
        try until("对话里找不到上次的任务") { self.latest(q, self.page.rows).matched }
        if let allow {
            // 只处理这一个请求。之后再有新的请求，仍交给调用方决定。
            var request: Request?
            try until("任务 \(job.chat) 没有等待授权的请求，可用 gsa --resume \(job.chat) 取结果", seconds: 3) {
                request = self.latest(q, self.page.rows).request
                return request != nil
            }
            if let request { try answer(request, allow: allow, q) }
        }
        do {
            let answer = try waitForReply(q, timeout: timeout, agent: page.agent, repeatedRows: nil,
                                          allow: false, folders: job.folders, chat: { job.chat }, matched: {})
            return Reply(question: q, answer: answer, temporary: false, chat: job.chat)
        } catch { job.settle(error); throw error }
    }

    private func answer(_ request: Request, allow: Bool, _ q: String) throws {
        guard let button = allow ? request.allow : request.deny else { throw Failure("授权请求里没有对应的按钮：\(request.title)") }
        button.press()
        try until("授权请求没有响应：\(request.title)", seconds: 8) { self.latest(q, self.page.rows).request?.title != request.title }
        log("[\(allow ? "已允许" : "已拒绝")] \(request.title)")
    }

    /// 回答已经取得后才调用，失败由调用方提示，不影响回答输出。
    func cleanup(_ reply: Reply) throws {
        guard latest(reply.question, page.rows).matched else { throw Failure("当前对话已变化，未清理") }
        if reply.temporary {
            // 临时对话本来就不进历史，退出即可。不退出会挡住下一次 --new。
            try leaveTemporary()
        } else {
            guard let id = reply.chat else { throw Failure("无法确认本次新建的对话，未删除") }
            try delete(id)
        }
    }

    private func waitForReply(_ q: String, timeout: Double, agent: Bool, repeatedRows: Int?,
                              allow: Bool, folders: [String], chat: () -> String?, matched: () -> Void) throws -> String {
        func hint(_ s: String) -> String { chat().map { s.replacingOccurrences(of: "ID", with: $0) } ?? "请到 Gemini 查看，勿重复发送" }
        let start = now
        // 客户端偶尔会一直停在“正在回答”而没有内容。按无进展时长判断，不影响仍在推进的长任务。
        // 任务会执行工具，单步可能很久，因此放宽。--timeout 0 表示完全不限。
        let patience: Double = timeout == 0 ? .infinity : agent ? 600 : 180
        // 界面重绘或回答刚结束时会有一瞬间读不到问题，持续一段时间对不上才算对话被切换。
        var last = "", stable = now, bound = false, seen = start
        var signature = 0, progress = start
        while timeout == 0 || now - start < timeout {
            pause(0.45)
            let p = page
            // 重复提问时，客户端可能短暂保留上一轮的完整答案。
            if let n = repeatedRows, p.rows.count <= n && !bound {
                seen = now
                if now-start > 15 { throw Failure("无法确认重复提问已产生新消息，请检查原对话") }
                continue
            }
            let busy = p.busy, turn = latest(q, p.rows)
            if turn.matched { bound = true; seen = now; matched() }
            if !turn.matched && now-seen > 12 { throw Failure("\(Self.locked ? "Mac 已锁屏" : "Gemini 切换到了别的对话")，任务可能仍在运行。\(hint("用 gsa --resume ID 继续等结果"))", code: chat() == nil ? 2 : 4) }
            if turn.signature != signature { signature = turn.signature; progress = now }
            // 调用方指定的文件夹直接允许。其他请求可能是发消息、操作应用或联网，
            // 默认立刻交回调用方判断，而不是干等，也不擅自放行。
            if turn.matched, let request = turn.request {
                guard allow || request.isAccess(to: folders) else {
                    throw Failure("Gemini 请求授权：\(request.title) \(request.text)\n\(hint("用 gsa --allow --resume ID 允许并继续，或 gsa --deny --resume ID 拒绝并继续"))", code: 3)
                }
                try answer(request, allow: true, q)
                progress = now
                continue
            }
            // 被停止的回答也带操作栏，不能当成完整结果返回。
            if turn.matched && turn.stopped { throw Failure("回答已被停止") }
            if now - progress > patience {
                // 已判定卡住，继续占着只会挡住后面的调用。
                if turn.matched { _ = try? stop() }
                throw Failure("Gemini 已 \(Int(patience)) 秒没有任何进展，已停止本次回答")
            }
            if !turn.matched || busy || turn.answer.isEmpty || turn.answer != last {
                last = turn.answer; stable = now; continue
            }
            if now-stable >= 1 { return turn.answer }
        }
        throw Failure("等待超时，任务仍在运行。\(hint("用 gsa --resume ID 继续等结果"))", code: chat() == nil ? 2 : 4)
    }
}
