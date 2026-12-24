import Foundation
import Darwin

let usage = """
gsa · Gemini SubAgent for macOS
  gsa --new "任务"             新建任务并等待结果（默认用任务模式）
  gsa --resume ID "追问"       在指定对话继续。不写 --resume 则用窗口当前的对话
  gsa --resume ID             继续等之前的任务并取回结果
  gsa --file 图片或文件 "问题"  附上文件，可多次指定
  gsa --new -                 从标准输入读取 UTF-8 提问

选项
  --task FOLDER      新建任务，并允许 Gemini 访问这个文件夹。写路径，或已关联文件夹的名称
  --ssh HOST[:FOLDER]  让 Gemini 操作这台远程机器。写 用户@主机 或 ~/.ssh/config 里的名称，
                     要能免密登录。可与 --task 或 --resume 同用
  --allow            允许 Gemini 在本次任务中提出的所有授权请求
  --always           同 --allow，并对能选的请求点“始终允许”，以后不再询问
  --chat             新建普通聊天，不用任务模式
  --temporary        新建临时对话，不进历史，也不保存本地副本
  --mode NAME        选择模型
  --cleanup          取得回答后删除本次新建的对话。临时对话则直接退出
  --timeout SECONDS  回答等待上限，默认 3600 秒，0 不限
  --no-save          不保存本地 Markdown
  --dry-run          仅预览拼接后的提问，不连接 Gemini

授权
  Gemini 请求访问 --task 或 --file 指定的文件夹，或在 --ssh 指定的机器上执行命令时，
  会自动允许，包括修改和删除。请求其他权限（联网、
  操作应用、发消息等）时以退出码 3 返回，请求内容写在标准错误里，再选择：
  gsa --allow --resume ID   允许这一个请求，继续等待结果
  gsa --always --resume ID  始终允许，以后不再询问。没有这个选项的请求只允许一次
  gsa --deny --resume ID    拒绝这一个请求，继续等待结果
  gsa --choose "文字" --resume ID  点指定的选项，用于上面几种都不合适的请求
  不写 --resume 则处理最近的任务。

管理
  gsa --chats            列出侧栏对话的 ID 和标题
  gsa --delete-chat ID   按 ID 删除对话，可多次指定，不可恢复
  gsa --stop             停止窗口里正在进行的回答，加 --resume ID 则停止指定对话
  gsa --modes            列出可选模型
  gsa --doctor           检查权限和窗口，不发送

--file 会把文本直接拼进问题。图片、PDF 等其他文件会新建任务，由 Gemini 按路径原地读取。
回答写到标准输出，对话 ID 等信息写到标准错误。
退出码 0 成功，2 失败，3 等待授权，4 任务仍在运行，可用 --resume 继续等，
5 需要有人到 Mac 前处理（macOS 的权限框、密码等），处理后用 --resume 继续。
可以同时运行多个调用，任务会并行。--chat 和 --temporary 等回答时会让其他调用排队。
"""
struct Failure: Error, CustomStringConvertible {
    let description: String, code: Int32
    init(_ message: String, code: Int32 = 2) { description = message; self.code = code }
}
/// 展开 ~ 并解析符号链接，用来比较文件和文件夹的真实位置。
func canonicalPath(_ path: String) -> String {
    let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
    return (try? url.resourceValues(forKeys: [.canonicalPathKey]))?.canonicalPath ?? url.path
}
let stateFolder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/gsa")
func log(_ s: String) { FileHandle.standardError.write(Data((s+"\n").utf8)) }

struct Options {
    var new = false, chat = false, temporary = false, save = true, dry = false
    var allow = false, always = false, deny = false, choice: String?
    var stop = false, modes = false, doctor = false, chats = false, cleanup = false
    var prompt: String?, folder: String?, mode: String?
    var conversation: String?, remote: Remote?
    var texts: [String] = [], attachments: [String] = [], deletions: [String] = []
    var timeout = 3600.0
    var task: Bool { new && !chat && !temporary }
    /// 不带问题：回到之前的任务，处理授权或取结果。
    var resume: Bool { prompt == nil && !stop && (decision != nil || conversation != nil) }
    var decision: Decision? { allow ? .allow : always ? .always : deny ? .deny : choice.map { .choose($0) } }
    /// --task 写的是路径时的真实位置。不含斜杠的当作已关联文件夹的名称，避免与当前目录下的同名文件夹混淆。
    var folderPath: String? { folder.flatMap { $0.contains("/") || [".", "..", "~"].contains($0) ? canonicalPath($0) : nil } }
    /// 调用方明确交给 Gemini 的文件夹名称。
    var grants: [String] {
        (attachments.map { ($0 as NSString).deletingLastPathComponent } + [folderPath].compactMap { $0 }).map { ($0 as NSString).lastPathComponent }
    }

    init(_ args: [String]) throws {
        var it = args.makeIterator()
        func value(_ flag: String) throws -> String {
            guard let s = it.next(), !s.isEmpty, !s.hasPrefix("--") else { throw Failure("\(flag) 缺少参数") }
            return s
        }
        /// 标题可能重复，只收 ID。Windows 版按标题删除有误删同名对话的风险。
        func chatID(_ flag: String) throws -> String {
            let id = try value(flag)
            guard id.range(of: "^c_[0-9a-zA-Z]+$", options: .regularExpression) != nil else {
                throw Failure("\(flag) 需要对话 ID（形如 c_1a2b3c），可用 gsa --chats 查看")
            }
            return id
        }
        var explicitNew = false, literal = false, files: [String] = []
        while let a = it.next() {
            if !literal && a.hasPrefix("-") && a != "-" {
                switch a {
                case "--": literal = true
                case "--new": new = true; explicitNew = true
                case "--chat": chat = true; new = true
                case "--temporary": temporary = true; new = true; save = false
                case "--cleanup": cleanup = true
                case "--allow": allow = true
                case "--always": always = true
                case "--deny": deny = true
                case "--choose": choice = try value(a)
                case "--chats": chats = true
                case "--stop": stop = true
                case "--resume": conversation = try chatID(a)
                case "--delete-chat":
                    let id = try chatID(a)
                    if !deletions.contains(id) { deletions.append(id) }
                case "--no-save": save = false
                case "--mode": mode = try value(a)
                case "--modes": modes = true
                case "--doctor": doctor = true
                case "--task": folder = try value(a); new = true
                case "--ssh": remote = try Remote(value(a)); new = true
                case "--file": files.append(try value(a))
                case "--dry-run": dry = true
                case "--timeout":
                    guard let n = Double(try value(a)), n.isFinite, n >= 0 else { throw Failure("等待秒数必须为非负数") }
                    timeout = n
                case "--help", "-h": print(usage); exit(0)
                default: throw Failure("未知选项 \(a)，请运行 gsa --help")
                }
            } else {
                guard prompt == nil else { throw Failure("请把问题放在一对引号内") }
                prompt = a
            }
        }
        for file in files { try add(file) }
        if let path = folderPath {
            var isFolder: ObjCBool = false
            guard FileManager.default.fileExists(atPath: path, isDirectory: &isFolder), isFolder.boolValue else { throw Failure("找不到文件夹：\(path)") }
        }
        if [allow, always, deny, choice != nil].filter({ $0 }).count > 1 { throw Failure("--allow、--always、--deny 和 --choose 只能选一个") }
        if (deny || choice != nil) && prompt != nil { throw Failure("--deny 和 --choose 只能单独使用，用来处理正在等待的请求") }
        if conversation != nil {
            if chat || temporary || explicitNew { throw Failure("--resume 是回到已有对话，不能与 --new、--chat 或 --temporary 一起使用") }
            // 已关联文件夹只能在新建任务时选，追问时靠完整路径让 Gemini 请求访问。
            if folder != nil && folderPath == nil { throw Failure("与 --resume 一起使用时，--task 要写文件夹路径") }
            new = false
        } else if !attachments.isEmpty { new = true }
        if (temporary || chat) && (folder != nil || remote != nil || !attachments.isEmpty) {
            throw Failure("图片、附件、--task 和 --ssh 需要任务模式，不能与 --chat 或 --temporary 一起使用")
        }
        if temporary && chat { throw Failure("--chat 和 --temporary 只能选一个") }
        // 不带 --new 时当前对话里可能有用户自己的内容，不能整条删掉。
        if cleanup && !new { throw Failure("--cleanup 只能和 --new、--task 或 --temporary 一起使用") }
        let standalone = [modes, doctor, chats, stop, resume, !deletions.isEmpty].filter { $0 }.count
        if standalone > 0 {
            guard standalone == 1 && prompt == nil && texts.isEmpty && mode == nil && !new && !dry else {
                throw Failure("--modes、--doctor、--chats、--stop、--delete-chat，以及不带问题的 --allow、--always、--deny、--choose 需要单独使用")
            }
        } else if prompt == nil { throw Failure(usage) }
    }

    /// 文本拼进提问，不需要文件访问权限。其他文件和过长的文本只传路径，由任务模式原地读取。
    private mutating func add(_ path: String) throws {
        let real = canonicalPath(path), url = URL(fileURLWithPath: real)
        guard (try? url.resourceValues(forKeys: [.isRegularFileKey]))?.isRegularFile == true else {
            throw Failure("找不到文件或不是普通文件：\(path)")
        }
        let file = try FileHandle(forReadingFrom: url)
        defer { try? file.close() }
        // 多读一个字节判断是否超长。不截断，避免把残缺的内容当成完整文件。
        let data = try file.read(upToCount: 1_600_001) ?? Data()
        if data.count <= 1_600_000, let body = String(data: data, encoding: .utf8), body.count <= 300_000, !body.contains("\0") {
            texts.append("\n\n===== 文件 \(url.lastPathComponent) =====\n\(body)")
        } else { attachments.append(real) }
    }

    func question() throws -> String {
        var text = prompt ?? ""
        if text == "-" {
            guard let input = String(data: FileHandle.standardInput.readDataToEndOfFile(), encoding: .utf8) else {
                throw Failure("标准输入必须是 UTF-8")
            }
            text = input
        }
        text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { throw Failure("问题不能为空") }
        text += texts.joined()
        if !attachments.isEmpty {
            // 给出完整路径并要求不要搜索。否则 Gemini 会先请求授权在整台电脑上找文件。
            text += "\n\n请直接读取以下本地文件，不要搜索其他位置：\n" + attachments.joined(separator: "\n")
        }
        if let path = folderPath { text += "\n\n工作文件夹：\n\(path)" }
        if let remote { text += "\n\n" + remote.instructions }
        guard text.count <= 400_000, !text.contains("\0") else { throw Failure("问题含空字节或超过 40 万字符") }
        return text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
    }
}

func run(_ options: Options) throws {
    let q = options.prompt == nil ? "" : try options.question()
    if options.dry { print(q); return }
    if options.doctor { try Gemini.doctor(); return }
    // 停止当前回答是用来打断正在等待的 gsa 的，不能被它持有的锁挡住。指定对话时要切换窗口，仍需排队。
    if options.stop && options.conversation == nil { log(try Gemini(launch: false).stop() ? "[已停止]" : "[没有正在进行的回答]"); return }
    let state = stateFolder
    try FileManager.default.createDirectory(at: state, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    let lock = try WindowLock(state.appendingPathComponent("window.lock"))
    guard lock.acquire(until: options.timeout == 0 ? .infinity : now + options.timeout,
                       waiting: { log("[另一个 gsa 正在操作 Gemini 窗口，排队中]") }) else { throw Failure("排队超时，本次没有发送") }
    let app = try Gemini(lock: lock)
    if options.stop { log(try app.stop(options.conversation) ? "[已停止]" : "[没有正在进行的回答]"); return }
    if options.modes { print(try app.models(nil).joined(separator: "\n")); return }
    if options.chats { print(try app.chats().joined(separator: "\n")); return }
    if !options.deletions.isEmpty {
        for id in options.deletions { try app.delete(id); Job.clear(id); log("[deleted: \(id)]") }
        return
    }
    let reply: Reply
    var cleanup = options.cleanup, save = options.save
    if options.resume {
        guard let job = Job.load(options.conversation) else { throw Failure("没有这个任务的记录。结果取回后记录会删除，本地副本在 \(state.path)/ask") }
        reply = try app.resume(job, decision: options.decision, timeout: options.timeout)
        cleanup = job.cleanup; save = job.save
    } else {
        reply = try app.ask(q, options)
    }
    print(reply.answer)
    if save && !reply.temporary {
        do {
            let folder = state.appendingPathComponent("ask")
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            let file = folder.appendingPathComponent("\(Int(Date().timeIntervalSince1970))-\(UUID().uuidString.prefix(8)).md")
            try Data("# Q\n\n\(reply.question.prefix(4000))\n\n# A\n\n\(reply.answer)\n".utf8).write(to: file, options: .withoutOverwriting)
            log("[saved: \(file.path)]")
        } catch { log("已取得回答，但本地保存失败：\(error)") }
    }
    // 清理放在输出和保存之后，清理失败也不会丢回答。输出到管道时有缓冲，先写出去。
    fflush(stdout)
    if let chat = reply.chat { Job.clear(chat) }
    if cleanup {
        do {
            try app.cleanup(reply)
            log(reply.temporary ? "[temporary chat closed]" : "[deleted: \(reply.chat ?? "")]")
        } catch { log("已取得回答，但清理失败：\(error)") }
    }
}
umask(0o077)
do { try run(Options(Array(CommandLine.arguments.dropFirst()))) }
catch { log("gsa: \(error)"); exit((error as? Failure)?.code ?? 2) }
