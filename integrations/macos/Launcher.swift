// Finder's only warm-launch operation is the same user-scoped "show" as the CLI.
// Never enter the checkout, run a model, submit a draft or request microphone access.
import AppKit
import Darwin

private func owned(_ path: String, _ type: mode_t) -> Bool {
    var item = stat()
    return lstat(path, &item) == 0 && item.st_mode & S_IFMT == type &&
        item.st_uid == getuid() && item.st_mode & 0o077 == 0
}

private struct Reply: Decodable { let ok: Bool }

private var directory: String {
    let xdg = ProcessInfo.processInfo.environment["XDG_RUNTIME_DIR"] ?? ""
    let root = xdg.hasPrefix("/") ? xdg : NSHomeDirectory() + "/.cache"
    return root + "/skydive-agent"
}

private func held(_ name: String) -> Bool {
    // A leftover file from a prior launch is not evidence of a running build.
    let path = directory + "/" + name
    guard owned(directory, S_IFDIR), owned(path, S_IFREG) else { return false }
    let fd = Darwin.open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    guard fd >= 0 else { return false }
    defer { close(fd) }
    return flock(fd, LOCK_SH | LOCK_NB) != 0 && errno == EWOULDBLOCK
}

private func revealRunningDesk() -> Bool {
    let path = directory + "/desk.sock"
    guard owned(directory, S_IFDIR), owned(path, S_IFSOCK) else { return false }

    var address = sockaddr_un()
    address.sun_family = sa_family_t(AF_UNIX)
    address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
    let bytes = Array(path.utf8) + [0]
    guard bytes.count <= MemoryLayout.size(ofValue: address.sun_path) else { return false }
    withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard fd >= 0 else { return false }
    defer { close(fd) }
    var timeout = timeval(tv_sec: 2, tv_usec: 0)
    let size = socklen_t(MemoryLayout<timeval>.size)
    var yes: Int32 = 1
    guard setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, socklen_t(MemoryLayout<Int32>.size)) == 0,
          setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, size) == 0,
          setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, size) == 0 else { return false }
    let connected = withUnsafePointer(to: &address) { ptr in
        ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
        }
    }
    let packet = Data("{\"op\":\"show\"}\n".utf8)
    guard connected == 0, packet.withUnsafeBytes({ send(fd, $0.baseAddress, $0.count, 0) }) == packet.count
    else { return false }
    var buffer = [UInt8](repeating: 0, count: 256)
    var data = Data()
    let deadline = ProcessInfo.processInfo.systemUptime + 2
    while data.count < 512 && ProcessInfo.processInfo.systemUptime < deadline {
        let count = recv(fd, &buffer, buffer.count, 0)
        guard count > 0 else { break }
        data.append(contentsOf: buffer.prefix(count))
        if data.last == 10 { return (try? JSONDecoder().decode(Reply.self, from: data))?.ok == true }
    }
    return false
}

private final class Launcher: NSObject, NSApplicationDelegate {
    private var pending = false
    private var exitTimer: Timer?

    private func handedOff() {
        pending = false
        exitTimer?.invalidate()
        // Keep the Launch Services target alive while its desk owns the lock.
        // Terminating between two Finder/Open events produces errConnectionInvalid.
        exitTimer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] timer in
            guard let self, !self.pending else { return }
            if !held("desk.lock") && !held("launcher.lock") {
                timer.invalidate()
                NSApp.terminate(nil)
            }
        }
    }

    func applicationDidFinishLaunching(_ note: Notification) { open() }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        open()
        return false
    }

    private func open() {
        // Launch Services can deliver a second double-click before the first
        // handoff finishes. One show (never a toggle) serves both.
        guard !pending else { return }
        exitTimer?.invalidate()
        pending = true
        DispatchQueue.global(qos: .userInitiated).async {
            let shown = revealRunningDesk()
            DispatchQueue.main.async {
                if shown { self.handedOff() }
                else { self.start() }
            }
        }
    }

    private func start() {
        // Pass the URL to Terminal via Launch Services. The launcher itself
        // doesn't need Files and Folders access to the user's Documents.
        let workspace = NSWorkspace.shared
        guard let url = Bundle.main.url(forResource: "Skydive", withExtension: "command"),
              let terminal = workspace.urlForApplication(withBundleIdentifier: "com.apple.Terminal")
        else { failure(); return }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = false
        workspace.open([url], withApplicationAt: terminal, configuration: configuration) { app, error in
            DispatchQueue.main.async {
                if app == nil || error != nil { self.failure() }
                else { self.waitForDesk() }
            }
        }
    }

    private func waitForDesk() {
        // Opening a URL in Terminal does not prove that the script succeeded.
        // Keep this single launcher around to coalesce further Finder clicks.
        DispatchQueue.global(qos: .userInitiated).async {
            let began = ProcessInfo.processInfo.systemUptime
            while true {
                Thread.sleep(forTimeInterval: 0.25)
                if revealRunningDesk() {
                    DispatchQueue.main.async { self.handedOff() }
                    return
                }
                let elapsed = ProcessInfo.processInfo.systemUptime - began
                // Allow a slow first Swift build, but report an unresponsive
                // existing desk without waiting for the full build deadline.
                if elapsed >= 90 || (elapsed >= 10 && (!held("launcher.lock") || held("desk.lock"))) {
                    DispatchQueue.main.async { self.failure() }
                    return
                }
            }
        }
    }

    private func failure() {
        NSApp.setActivationPolicy(.accessory)
        let alert = NSAlert()
        alert.messageText = "Skydive 입력창을 열지 못했습니다."
        alert.informativeText = "터미널에서 설치 폴더 접근 권한과 실행 오류를 확인한 뒤 Skydive.command를 다시 여세요."
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
        NSApp.terminate(nil)
    }
}

if CommandLine.arguments.dropFirst().elementsEqual(["--show-only"]) {
    exit(revealRunningDesk() ? 0 : 1)
}
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
private let launcher = Launcher()
app.delegate = launcher
app.run()
