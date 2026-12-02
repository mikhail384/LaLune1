import Cocoa
import FlutterMacOS

@main
@MainActor
class AppDelegate: FlutterAppDelegate {
  private let apiURL = URL(string: "http://127.0.0.1:1062")!
  private let instance = UUID().uuidString
  private var launchPending = true
  private var quitPending = false
  private var ownsBackend = false

  private struct BackendStatus: Decodable {
    let ok: Bool
    let os: String
    let platform: String
    let instance: String?
  }

  override func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
    return true
  }

  override func applicationSupportsSecureRestorableState(_ app: NSApplication) -> Bool {
    return true
  }

  override func applicationDidFinishLaunching(_ notification: Notification) {
    super.applicationDidFinishLaunching(notification)
    Task {
      await ensureBackend()
    }
  }

  override func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
    guard launchPending || ownsBackend else { return .terminateNow }
    if !quitPending {
      quitPending = true
      if !launchPending { stopBackend() }
    }
    return .terminateLater
  }

  private func backendStatus() async -> BackendStatus? {
    var request = URLRequest(url: apiURL.appendingPathComponent("ping"))
    request.timeoutInterval = 1
    guard let (data, response) = try? await URLSession.shared.data(for: request),
          (response as? HTTPURLResponse)?.statusCode == 200,
          let status = try? JSONDecoder().decode(BackendStatus.self, from: data),
          status.ok, status.os == "macos", status.platform == "desktop" else { return nil }
    return status
  }

  private func ensureBackend() async {
    if await backendStatus() != nil {
      finishLaunch()
      return
    }
    guard let binary = Bundle.main.url(forResource: "lalune-backend", withExtension: nil),
          FileManager.default.isExecutableFile(atPath: binary.path) else {
      finishLaunch(error: "В приложении отсутствует исполняемый файл службы LaLune.")
      return
    }

    let assignments = ["LALUNE_MACOS_INSTANCE=" + instance]
    let arguments = (assignments + [binary.path]).map {
      "'" + $0.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
    let command = "umask 022; /usr/bin/nohup /usr/bin/env " +
      arguments.joined(separator: " ") + " </dev/null >/dev/null 2>&1 &"
    let escaped = command.replacingOccurrences(of: "\\", with: "\\\\")
      .replacingOccurrences(of: "\"", with: "\\\"")

    let script = "do shell script \"\(escaped)\" with administrator privileges"
    if let error = await launchElevated(script: script) {
      finishLaunch(error: error)
      return
    }

    let deadline = ProcessInfo.processInfo.systemUptime + 8
    repeat {
      if let status = await backendStatus() {
        finishLaunch(ownsBackend: status.instance == instance)
        return
      }
      try? await Task.sleep(nanoseconds: 250_000_000)
    } while ProcessInfo.processInfo.systemUptime < deadline
    finishLaunch(error: "Служба LaLune не ответила на порту 1062. Проверьте, не запущена ли другая версия LaLune или другое приложение на этом порту.")
  }

  private func launchElevated(script: String) async -> String? {
    await withCheckedContinuation { continuation in
      let task = Process()
      let errors = Pipe()
      task.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
      task.arguments = ["-e", script]
      task.standardError = errors
      task.terminationHandler = { process in
        let output = errors.fileHandleForReading.readDataToEndOfFile()
        let details = String(decoding: output, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        let error = details.isEmpty ? "Не удалось получить права администратора." : details
        continuation.resume(returning: process.terminationStatus == 0 ? nil : error)
      }
      do {
        try task.run()
      } catch {
        continuation.resume(returning: error.localizedDescription)
      }
    }
  }

  private func finishLaunch(ownsBackend: Bool = false, error: String? = nil) {
    launchPending = false
    self.ownsBackend = ownsBackend
    if quitPending {
      stopBackend()
    } else if let error {
      let alert = NSAlert()
      alert.messageText = "Не удалось запустить службу LaLune"
      alert.informativeText = error
      alert.runModal()
    }
  }

  private func stopBackend() {
    guard ownsBackend else {
      NSApp.reply(toApplicationShouldTerminate: true)
      return
    }
    var request = URLRequest(url: apiURL.appendingPathComponent("shutdown"))
    request.httpMethod = "POST"
    request.timeoutInterval = 2
    request.setValue(instance, forHTTPHeaderField: "X-LaLune-Instance")
    Task {
      _ = try? await URLSession.shared.data(for: request)
      NSApp.reply(toApplicationShouldTerminate: true)
    }
  }
}
