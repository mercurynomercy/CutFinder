import Darwin
import Foundation
import Observation

enum BackendStatus: Equatable {
    case stopped, provisioning, starting, ready
    case error(String)

    var label: String {
        switch self {
        case .stopped: String(localized: "已停止")
        case .provisioning: String(localized: "安装中")
        case .starting: String(localized: "启动中")
        case .ready: String(localized: "运行中")
        case .error: String(localized: "错误")
        }
    }
    var isReady: Bool { self == .ready }
}

/// Runs the Python FastAPI engine (`cutfinder.api.app`) as a child process.
///
/// - Debug builds use the repo's own `backend/` (+ its `.venv` from `make setup`).
/// - Release builds sync the bundled payload to Application Support and provision
///   uv / ffmpeg / the venv on launch (same steps as the old WKWebView shell).
///
/// The child carries a parent-PID watchdog, so it exits within a second of the
/// app going away by any route (quit, crash, kill -9) — no orphan servers.
@Observable
final class BackendManager {
    private(set) var status: BackendStatus = .stopped
    private(set) var port: Int = 5080
    private(set) var steps: [ProvisionStep: StepStatus] = [:]
    private(set) var setupLog: [String] = []

    @ObservationIgnored private var process: Process?
    @ObservationIgnored private var intentionalStop = false
    @ObservationIgnored private var healthTask: Task<Void, Never>?
    @ObservationIgnored private var logHandle: FileHandle?
    @ObservationIgnored let paths = PayloadPaths.userDefault()

    /// Repo backend dir baked in by Debug builds (empty in Release).
    let devBackendDir: URL? = {
        guard let s = Bundle.main.object(forInfoDictionaryKey: "CutFinderDevBackendDir") as? String,
              !s.isEmpty, PayloadPaths.bundledPayloadDir() == nil else { return nil }
        return URL(fileURLWithPath: s).standardizedFileURL
    }()

    var isDevMode: Bool { devBackendDir != nil }
    var backendDir: URL { devBackendDir ?? paths.backendDir }
    var baseURL: URL { URL(string: "http://127.0.0.1:\(port)")! }
    var logFileURL: URL { paths.logFile }

    // MARK: Launch

    /// Provision (Release only), then start the server.
    func launch() {
        guard process == nil, status != .provisioning else { return }
        if isDevMode { start(); return }

        status = .provisioning
        steps = [:]
        setupLog = []
        let paths = self.paths
        let onStep: @Sendable (ProvisionStep, StepStatus) -> Void = { [weak self] step, st in
            Task { @MainActor in self?.steps[step] = st }
        }
        let onLog: @Sendable (String) -> Void = { [weak self] line in
            Task { @MainActor in self?.appendSetup(line) }
        }
        Task { [weak self] in
            let result = await Task.detached { () -> String? in
                do {
                    try Provisioner(paths: paths).run(onStep: onStep, onLog: onLog)
                    return nil
                } catch {
                    return (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
                }
            }.value
            guard let self else { return }
            if let err = result { self.status = .error(err) } else { self.start() }
        }
    }

    private func start() {
        guard process == nil else { return }
        let python = backendDir.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            status = .error(isDevMode
                ? String(localized: "找不到 \(python.path)。请先在仓库根目录运行 make setup。")
                : String(localized: "Python 环境缺失，请重新运行安装。"))
            return
        }
        killStalePID()
        port = Self.freePort(startingAt: 5080)
        intentionalStop = false
        status = .starting
        openLogFile()
        writeLog("==================== launch \(Date()) port \(port) ====================")

        let watchdog = """
        import os, sys, threading, time, runpy
        _ppid = int(os.environ["CUTFINDER_PARENT_PID"])
        def _watch():
            while True:
                time.sleep(1)
                try: os.kill(_ppid, 0)
                except OSError: os._exit(0)
        threading.Thread(target=_watch, daemon=True).start()
        sys.argv = ["uvicorn", "cutfinder.api.app:app", "--host", "127.0.0.1", "--port", "\(port)", "--timeout-graceful-shutdown", "5"]
        runpy.run_module("uvicorn", run_name="__main__")
        """
        let p = Process()
        p.executableURL = python
        p.arguments = ["-c", watchdog]
        p.currentDirectoryURL = backendDir
        let extra = [
            "CUTFINDER_PORT": String(port),
            "CUTFINDER_PARENT_PID": String(ProcessInfo.processInfo.processIdentifier),
            "PYTHONUNBUFFERED": "1",
        ]
        p.environment = Shell.augmentedEnvironment(extra: extra)
        p.standardOutput = logHandle
        p.standardError = logHandle
        p.terminationHandler = { [weak self] proc in
            let code = proc.terminationStatus
            Task { @MainActor in self?.handleTermination(code: code) }
        }
        do {
            try p.run()
            process = p
            try? "\(p.processIdentifier)".write(to: paths.pidFile, atomically: true, encoding: .utf8)
            startHealthPolling()
        } catch {
            status = .error(String(localized: "无法启动服务：\(error.localizedDescription)"))
        }
    }

    func stop() async {
        guard let p = process else { return }
        intentionalStop = true
        healthTask?.cancel()
        let pid = p.processIdentifier
        p.terminate()
        for _ in 0..<60 where p.isRunning { try? await Task.sleep(for: .milliseconds(100)) }
        if p.isRunning { kill(pid, SIGKILL) }
        process = nil
        try? FileManager.default.removeItem(at: paths.pidFile)
        status = .stopped
    }

    /// Synchronous stop for applicationWillTerminate.
    func stopSync() {
        guard let p = process else { return }
        intentionalStop = true
        let pid = p.processIdentifier
        p.terminate()
        let deadline = Date().addingTimeInterval(4)
        while p.isRunning && Date() < deadline { usleep(50_000) }
        if p.isRunning { kill(pid, SIGKILL) }
        try? FileManager.default.removeItem(at: paths.pidFile)
    }

    func restart() async {
        await stop()
        launch()
    }

    // MARK: Health

    private func startHealthPolling() {
        healthTask?.cancel()
        let url = baseURL.appendingPathComponent("api/library")
        healthTask = Task { [weak self] in
            let started = Date()
            while !Task.isCancelled {
                let ok = await Self.ping(url)
                guard let self else { return }
                if ok {
                    self.status = .ready
                } else if self.status == .ready {
                    self.status = .starting
                } else if self.status == .starting, Date().timeIntervalSince(started) > 90 {
                    self.status = .error(String(localized: "服务启动超时，请查看日志：\(self.paths.logFile.path)"))
                }
                try? await Task.sleep(for: .seconds(self.status == .ready ? 5 : 0.5))
            }
        }
    }

    nonisolated private static func ping(_ url: URL) async -> Bool {
        var req = URLRequest(url: url, timeoutInterval: 2)
        req.httpMethod = "GET"
        guard let (_, resp) = try? await URLSession.shared.data(for: req) else { return false }
        return (resp as? HTTPURLResponse)?.statusCode == 200
    }

    private func handleTermination(code: Int32) {
        healthTask?.cancel()
        process = nil
        try? FileManager.default.removeItem(at: paths.pidFile)
        if intentionalStop { return }
        status = .error(String(localized: "服务意外退出（代码 \(code)），请查看日志：\(paths.logFile.path)"))
    }

    // MARK: Logs

    private func appendSetup(_ line: String) {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        setupLog.append(trimmed)
        if setupLog.count > 500 { setupLog.removeFirst(setupLog.count - 500) }
        openLogFile()
        writeLog(trimmed)
    }

    private func openLogFile() {
        guard logHandle == nil else { return }
        let fm = FileManager.default
        try? fm.createDirectory(at: paths.supportDir, withIntermediateDirectories: true)
        let u = paths.logFile
        if let s = try? fm.attributesOfItem(atPath: u.path)[.size] as? Int, s > 10_000_000 {
            try? fm.removeItem(at: u.appendingPathExtension("1"))
            try? fm.moveItem(at: u, to: u.appendingPathExtension("1"))
        }
        if !fm.fileExists(atPath: u.path) { fm.createFile(atPath: u.path, contents: nil) }
        logHandle = try? FileHandle(forWritingTo: u)
        _ = try? logHandle?.seekToEnd()
    }

    private func writeLog(_ line: String) {
        logHandle?.write(Data((line + "\n").utf8))
    }

    // MARK: Process / port helpers

    /// A backend left over from a crashed run of an older build (pre-watchdog).
    private func killStalePID() {
        guard let s = try? String(contentsOf: paths.pidFile, encoding: .utf8),
              let pid = Int32(s.trimmingCharacters(in: .whitespacesAndNewlines)) else { return }
        var buf = [CChar](repeating: 0, count: 4096)
        if proc_pidpath(pid, &buf, UInt32(buf.count)) > 0 {
            let path = String(decoding: buf.prefix { $0 != 0 }.map { UInt8(bitPattern: $0) }, as: UTF8.self)
            if path.contains("python") {
                kill(pid, SIGKILL)
                for _ in 0..<30 where Darwin.kill(pid, 0) == 0 { usleep(100_000) }
            }
        }
        try? FileManager.default.removeItem(at: paths.pidFile)
    }

    nonisolated static func freePort(startingAt start: Int) -> Int {
        for p in start..<(start + 100) where isPortFree(p) { return p }
        return start
    }

    nonisolated static func isPortFree(_ port: Int) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(UInt16(port).bigEndian)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        let r = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) }
        }
        return r == 0
    }
}
