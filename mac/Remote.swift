import Foundation

/// 调用方用 --ssh 指定的远程机器。
/// Gemini 的命令沙箱读不到 ~/.ssh，所以由 gsa 登录并保持一条连接，Gemini 借用它执行命令，接触不到私钥。
/// 没有选择把 ~/.ssh 授权给 Gemini，那样它能读写私钥。
struct Remote: Codable {
    let host: String, folder: String?

    /// 形如 用户@主机 或 用户@主机:文件夹，也可以是 ~/.ssh/config 里的名称。
    /// 只收这些字符：它会出现在命令行里，不能带空格和引号，也不能以 - 开头被当成选项。
    init(_ text: String) throws {
        let parts = text.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        guard parts[0].range(of: "\\A[A-Za-z0-9_][A-Za-z0-9._@-]*\\z", options: .regularExpression) != nil else {
            throw Failure("--ssh 需要 用户@主机 或 用户@主机:文件夹。端口等设置请写在 ~/.ssh/config")
        }
        host = parts[0]
        folder = parts.count > 1 && !parts[1].isEmpty ? parts[1] : nil
        // 套接字路径最长 104 字节，ssh 建立时还会临时加一段后缀。
        guard socket.utf8.count <= 80 else { throw Failure("主机名太长，请在 ~/.ssh/config 里起一个短名称") }
    }

    /// 放在 /tmp 是因为沙箱读得到那里，而且路径够短。文件夹只有本人能进。
    private static let sockets = "/tmp/gsa-\(getuid())"
    private var socket: String { "\(Self.sockets)/\(host)" }
    /// 忽略 ssh 配置，因为沙箱里读不到，借用连接也用不着。
    private var opening: String { "ssh -F /dev/null -S \(socket) -o BatchMode=yes \(host) 'cd " }

    /// 附在提问后面，告诉 Gemini 怎么执行远程命令。
    var instructions: String {
        """
        远程机器：\(host)\(folder.map { "\n远程工作文件夹：\($0)" } ?? "")
        这是我自己有权使用的机器，我已经登录好，并授权你借用这条 SSH 连接完成上面的任务，不需要密钥，也不要读取密钥。
        在远程机器上执行任何操作，都用本机的执行命令工具（需要联网）运行下面这种格式，一次一条。整条命令就是这一个 ssh，前后不加别的：
        \(opening)远程文件夹 || exit 1
        远程脚本，可以多行'
        脚本要以 cd 开头，里面尽量用双引号，必须用单引号时写成 '\\''。写远程文件就在脚本里用 cat <<"EOF"。超过一分钟的任务在远程用 nohup 放到后台，再另外查看进度，要等就在远程脚本里 sleep，不要用云端的代码环境。
        """
    }

    /// 命令是否只在这台远程机器上执行，别的什么也不做。是的话不用再问调用方。
    /// 授权框会把换行显示成空格，所以只认“整段脚本在一对单引号里”：引号里的换行只影响远程，引号外一个字也不能多。
    /// 没有选择不用转义的 <<'EOF' 写法，因为看不到换行就无法确认结束标记后面没有本机命令。
    /// 脚本以 cd 加空格开头，是防止主机名后面藏着换行：那样整段会被当成本机的程序名，而没有程序叫这个名字。
    /// 按字节比较，因为 Swift 会把引号和后面的组合字符当成一个字符，从而漏掉引号。
    func covers(_ command: String) -> Bool {
        let bytes = Array(command.utf8), head = Array(opening.utf8), quote = UInt8(ascii: "'")
        guard bytes.count > head.count + 1, bytes.starts(with: head), bytes.last == quote, !bytes.contains(0) else { return false }
        var script = bytes[head.count ..< bytes.count - 1]
        while let i = script.firstIndex(of: quote) {
            guard script[i...].starts(with: "'\\''".utf8) else { return false }
            script = script[(i + 4)...]
        }
        return true
    }

    /// 确保连接可用。每次放行命令前都调用，所以中途断开也能接上；没人用 8 小时后 ssh 自己退出，不用另外清理。
    func connect() throws {
        guard mkdir(Self.sockets, 0o700) == 0 || errno == EEXIST else { throw Failure("无法创建 \(Self.sockets)") }
        // /tmp 谁都能写，别人可能抢先建好同名文件夹来冒充连接。
        var info = stat()
        guard lstat(Self.sockets, &info) == 0, info.st_mode & S_IFMT == S_IFDIR, info.st_uid == getuid(), info.st_mode & 0o077 == 0 else {
            throw Failure("\(Self.sockets) 不是只有你能访问的文件夹，已停止连接")
        }
        if try ssh(["-O", "check"]).status == 0 { return }
        // 连接留得久，中途很可能遇到 Mac 睡眠或换网络。不主动探测的话，断掉的连接看起来仍然可用，命令会一直卡住。
        let result = try ssh(["-fNM", "-o", "ControlPersist=8h", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                              "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"])
        // 同时启动的另一个 gsa 可能刚好先建好了连接。
        guard try result.status == 0 || ssh(["-O", "check"]).status == 0 else {
            throw Failure("登录 \(host) 失败：\(result.output)\n请先确认在终端里运行 ssh \(host) 不用输入密码就能登录")
        }
    }
    private func ssh(_ options: [String]) throws -> (status: Int32, output: String) {
        let process = Process(), log = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        // 转到后台的 ssh 会一直占着输出，用管道会等不到结尾，所以写到文件。
        guard FileManager.default.createFile(atPath: log.path, contents: nil) else { throw Failure("无法写入临时文件") }
        defer { try? FileManager.default.removeItem(at: log) }
        process.executableURL = URL(fileURLWithPath: "/usr/bin/ssh")
        process.arguments = ["-S", socket] + options + [host]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = try FileHandle(forWritingTo: log)
        try process.run()
        process.waitUntilExit()
        return (process.terminationStatus, ((try? String(contentsOf: log, encoding: .utf8)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines))
    }
}
