import Foundation

// Originally from the old WKWebView shell (packaging/macapp): payload paths, the
// first-run provisioning plan and its steps. Everything here is synchronous and
// runs off the main actor (BackendManager calls it from a detached task).

// MARK: - Shell

nonisolated struct ShellResult: Sendable {
    let exitCode: Int32
    let stdout: String
    let stderr: String
    var succeeded: Bool { exitCode == 0 }
}

nonisolated enum Shell {
    /// PATH with the usual uv / brew / ffmpeg locations prepended.
    static func augmentedPATH() -> String {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let existing = ProcessInfo.processInfo.environment["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        return "\(home)/.local/bin:/opt/homebrew/bin:/usr/local/bin:\(existing)"
    }

    static func augmentedEnvironment(extra: [String: String] = [:]) -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = augmentedPATH()
        for (k, v) in extra { env[k] = v }
        return env
    }

    @discardableResult
    static func run(_ executable: URL, arguments: [String], currentDirectory: URL? = nil) -> ShellResult {
        let p = Process()
        p.executableURL = executable
        p.arguments = arguments
        p.currentDirectoryURL = currentDirectory
        p.environment = augmentedEnvironment()
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        do { try p.run() } catch {
            return ShellResult(exitCode: -1, stdout: "", stderr: "failed to launch \(executable.path): \(error.localizedDescription)")
        }
        let o = out.fileHandleForReading.readDataToEndOfFile()
        let e = err.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return ShellResult(exitCode: p.terminationStatus,
                           stdout: String(decoding: o, as: UTF8.self),
                           stderr: String(decoding: e, as: UTF8.self))
    }

    @discardableResult
    static func bash(_ command: String, currentDirectory: URL? = nil) -> ShellResult {
        run(URL(fileURLWithPath: "/bin/sh"), arguments: ["-c", command], currentDirectory: currentDirectory)
    }

    static func toolExists(_ tool: String) -> Bool { bash("command -v \(tool)").succeeded }

    static func quoted(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }
}

// MARK: - Paths

/// Out-of-bundle runtime location. Nothing is ever written inside the .app.
nonisolated struct PayloadPaths: Sendable {
    let home: URL

    /// `CUTFINDER_HOME` relocates the app's support dir (UI tests / screenshot runs); launch with
    /// `HOME` set to the same path so the engine's `~/.cutfinder` follows.
    static func userDefault() -> PayloadPaths {
        let override = ProcessInfo.processInfo.environment["CUTFINDER_HOME"]
        return PayloadPaths(home: override.map { URL(fileURLWithPath: $0) } ?? FileManager.default.homeDirectoryForCurrentUser)
    }

    var supportDir: URL { home.appendingPathComponent("Library/Application Support/CutFinder", isDirectory: true) }
    var runtimeDir: URL { supportDir.appendingPathComponent("app", isDirectory: true) }
    var backendDir: URL { runtimeDir.appendingPathComponent("backend", isDirectory: true) }
    var venvPython: URL { backendDir.appendingPathComponent(".venv/bin/python") }
    var modelsDir: URL { runtimeDir.appendingPathComponent("models", isDirectory: true) }
    var logFile: URL { supportDir.appendingPathComponent("launch.log") }
    var pidFile: URL { supportDir.appendingPathComponent("backend.pid") }
    var setupMarker: URL { supportDir.appendingPathComponent(".setup-complete") }

    // "/models" keeps downloaded weights across launches (the payload has none, so
    // `--delete` would otherwise wipe them every time).
    static let rsyncExcludes = ["backend/.venv", "__pycache__", "/models"]

    /// The payload bundled into the .app by scripts/build-app.sh (absent in Debug builds).
    static func bundledPayloadDir() -> URL? {
        guard let r = Bundle.main.resourceURL else { return nil }
        let p = r.appendingPathComponent("payload", isDirectory: true)
        return FileManager.default.fileExists(atPath: p.path) ? p : nil
    }
}

// MARK: - Provisioning plan

nonisolated enum ProvisionStep: String, CaseIterable, Sendable {
    case payload, uv, ffmpeg, pythonEnv, models

    var title: String {
        switch self {
        case .payload: String(localized: "同步应用文件")
        case .uv: String(localized: "安装 uv")
        case .ffmpeg: String(localized: "安装 ffmpeg")
        case .pythonEnv: String(localized: "准备 Python 环境")
        case .models: String(localized: "下载人声分离模型")
        }
    }
}

nonisolated enum StepStatus: Equatable, Sendable {
    case waiting, running, done, skipped
    case guide(String)
    case failed(String)
}

nonisolated enum StepAction: Equatable, Sendable {
    case run, skip
    case guide(String)
}

nonisolated struct EnvironmentProbe: Sendable {
    var uvInstalled: Bool
    var ffmpegInstalled: Bool
    var brewInstalled: Bool
    var modelsPresent: Bool

    static func probe(_ paths: PayloadPaths) -> EnvironmentProbe {
        let custom = (ModelServerProbe.globalConfig()["models_dir"] as? String)?.trimmingCharacters(in: .whitespaces) ?? ""
        let root = custom.isEmpty ? paths.modelsDir : URL(fileURLWithPath: (custom as NSString).expandingTildeInPath)
        let demucs = root.appendingPathComponent("demucs/checkpoints")
        return EnvironmentProbe(
            uvInstalled: Shell.toolExists("uv"),
            ffmpegInstalled: Shell.toolExists("ffmpeg") && Shell.toolExists("ffprobe"),
            brewInstalled: Shell.toolExists("brew"),
            modelsPresent: FileManager.default.fileExists(atPath: demucs.path)
        )
    }

    func action(for step: ProvisionStep) -> StepAction {
        switch step {
        case .payload: .run  // rsync is idempotent
        case .uv: uvInstalled ? .skip : .run
        case .ffmpeg: ffmpegInstalled ? .skip : (brewInstalled ? .run : .guide(String(localized: "未安装 Homebrew，请先手动安装 ffmpeg：https://brew.sh")))
        case .pythonEnv: .run  // `uv sync` picks up dependency changes between app versions
        case .models: modelsPresent ? .skip : .run
        }
    }
}

nonisolated struct ProvisionError: LocalizedError {
    let step: ProvisionStep
    let detail: String
    var errorDescription: String? { String(localized: "「\(step.title)」失败：\(detail)") }
}

/// First-run provisioning for the bundled (Release) app. Synchronous; call off the main actor.
nonisolated struct Provisioner {
    let paths: PayloadPaths

    func run(onStep: @escaping @Sendable (ProvisionStep, StepStatus) -> Void,
             onLog: @escaping @Sendable (String) -> Void) throws {
        let env = EnvironmentProbe.probe(paths)
        onLog("环境探测：uv=\(env.uvInstalled) ffmpeg=\(env.ffmpegInstalled) brew=\(env.brewInstalled) models=\(env.modelsPresent)")
        for step in ProvisionStep.allCases {
            switch env.action(for: step) {
            case .skip:
                onStep(step, .skipped)
            case .guide(let reason):
                onStep(step, .guide(reason))
                throw ProvisionError(step: step, detail: reason)
            case .run:
                onStep(step, .running)
                do {
                    try perform(step, onLog: onLog)
                    onStep(step, .done)
                } catch {
                    let detail = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
                    onStep(step, .failed(detail))
                    throw ProvisionError(step: step, detail: detail)
                }
            }
        }
        try? "1".write(to: paths.setupMarker, atomically: true, encoding: .utf8)
    }

    private func perform(_ step: ProvisionStep, onLog: @Sendable (String) -> Void) throws {
        switch step {
        case .payload:
            guard let payload = PayloadPaths.bundledPayloadDir() else {
                throw ProvisionError(step: step, detail: String(localized: "找不到打包的应用文件（payload）"))
            }
            try FileManager.default.createDirectory(at: paths.runtimeDir, withIntermediateDirectories: true)
            var args = ["-a", "--delete"]
            for e in PayloadPaths.rsyncExcludes { args += ["--exclude", e] }
            args += [payload.path + "/", paths.runtimeDir.path]
            let r = Shell.run(URL(fileURLWithPath: "/usr/bin/rsync"), arguments: args)
            guard r.succeeded else { throw ProvisionError(step: step, detail: r.stderr.isEmpty ? r.stdout : r.stderr) }
            onLog("已同步应用文件 → \(paths.runtimeDir.path)")
        case .uv:
            let r = Shell.bash("curl -LsSf https://astral.sh/uv/install.sh | sh")
            onLog(r.stdout + r.stderr)
            guard r.succeeded else { throw ProvisionError(step: step, detail: String(localized: "uv 安装脚本失败，可参考 https://docs.astral.sh/uv/")) }
        case .ffmpeg:
            let r = Shell.bash("brew install ffmpeg")
            onLog(r.stdout + r.stderr)
            guard Shell.toolExists("ffmpeg"), Shell.toolExists("ffprobe") else {
                throw ProvisionError(step: step, detail: String(localized: "ffmpeg 安装后仍未找到，请确认 Homebrew 状态"))
            }
        case .pythonEnv:
            let frozen = Shell.bash("uv sync --frozen", currentDirectory: paths.backendDir)
            onLog(frozen.stdout + frozen.stderr)
            if frozen.succeeded { return }
            let plain = Shell.bash("uv sync", currentDirectory: paths.backendDir)
            onLog(plain.stdout + plain.stderr)
            guard plain.succeeded else { throw ProvisionError(step: step, detail: String(localized: "uv sync 失败，详见日志 \(paths.logFile.path)")) }
        case .models:
            // Best effort: a flaky network must not block first launch. The speech
            // model is not downloaded here — it loads lazily on first A-roll use.
            let warm = "from cutfinder.adapters.demucs_separator import DemucsSeparator; DemucsSeparator()._ensure_model_loaded()"
            let r = Shell.bash("\(Shell.quoted(paths.venvPython.path)) -c \(Shell.quoted(warm))", currentDirectory: paths.backendDir)
            onLog(r.stdout + r.stderr)
        }
    }
}

// MARK: - OpenAI-compatible model server probe

nonisolated enum ModelServerStatus: Equatable, Sendable {
    case ready
    case missingModels([String])
    case unreachable
}

nonisolated enum ModelServerProbe {
    /// Read `~/.cutfinder/config.json` (written by the Settings page).
    static func globalConfig() -> [String: Any] {
        let u = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".cutfinder/config.json")
        guard let d = try? Data(contentsOf: u),
              let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else { return [:] }
        return o
    }

    static func check() async -> ModelServerStatus {
        let cfg = globalConfig()
        let base = (cfg["OPENAI_BASE_URL"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "http://localhost:8000/v1"
        guard let url = URL(string: base.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/models") else { return .unreachable }
        var req = URLRequest(url: url, timeoutInterval: 3)
        if let key = cfg["OPENAI_API_KEY"] as? String, !key.isEmpty { req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization") }
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let list = obj["data"] as? [[String: Any]] else { return .unreachable }
        let ids = Set(list.compactMap { $0["id"] as? String })
        // Both fields default to one multimodal model — dedupe before reporting.
        let configured = [cfg["TEXT_MODEL"] as? String ?? "Qwen4-35B-A3B",
                          cfg["VISION_MODEL"] as? String ?? "Qwen4-35B-A3B"].filter { !$0.isEmpty }
        var seen = Set<String>()
        let required = configured.filter { seen.insert($0).inserted }
        let missing = required.filter { !ids.contains($0) }
        return missing.isEmpty ? .ready : .missingModels(missing)
    }
}
