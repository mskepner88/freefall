import Darwin
import Foundation

public enum SSHTunnelError: Error, LocalizedError {
    case invalidHost
    case exitedEarly(String)
    case timedOut(String)
    case portAllocationFailed

    public var errorDescription: String? {
        switch self {
        case .invalidHost: return "SSH host cannot be empty."
        case .exitedEarly(let detail): return "SSH tunnel exited early: \(detail)"
        case .timedOut(let detail): return "Timed out waiting for SSH tunnel: \(detail)"
        case .portAllocationFailed: return "Could not allocate a free loopback port."
        }
    }
}

/// Manages an encrypted `ssh -N -L 127.0.0.1:<local>:127.0.0.1:<remote>` tunnel to Mac Studio.
public final class SSHTunnelManager: @unchecked Sendable {
    public let sshHost: String
    public let remotePort: Int
    public private(set) var localPort: Int
    private var process: Process?
    private let lock = NSLock()

    public init(sshHost: String, remotePort: Int = 8790, localPort: Int = 0) {
        self.sshHost = sshHost.trimmingCharacters(in: .whitespacesAndNewlines)
        self.remotePort = remotePort
        self.localPort = localPort
    }

    public var serverURL: URL {
        URL(string: "http://127.0.0.1:\(localPort)")!
    }

    public static func buildArguments(sshHost: String, localPort: Int, remotePort: Int) -> [String] {
        [
            "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
            "-N",
            "-L", "127.0.0.1:\(localPort):127.0.0.1:\(remotePort)",
            sshHost,
        ]
    }

    public static func allocateFreeLoopbackPort() throws -> Int {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { throw SSHTunnelError.portAllocationFailed }
        defer { close(fd) }

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = 0
        addr.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))

        let bindResult = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bindResult == 0 else { throw SSHTunnelError.portAllocationFailed }

        var outAddr = sockaddr_in()
        var outLen = socklen_t(MemoryLayout<sockaddr_in>.size)
        let nameResult = withUnsafeMutablePointer(to: &outAddr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                getsockname(fd, $0, &outLen)
            }
        }
        guard nameResult == 0 else { throw SSHTunnelError.portAllocationFailed }
        return Int(UInt16(bigEndian: outAddr.sin_port))
    }

    private static func canConnectLoopback(port: Int) -> Bool {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }

        var addr = sockaddr_in()
        addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = UInt16(port).bigEndian
        addr.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))

        let res = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        return res == 0
    }

    public func start(timeoutSeconds: TimeInterval = 8.0) throws -> URL {
        guard !sshHost.isEmpty else { throw SSHTunnelError.invalidHost }
        if localPort <= 0 {
            localPort = try Self.allocateFreeLoopbackPort()
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/ssh")
        proc.arguments = Self.buildArguments(sshHost: sshHost, localPort: localPort, remotePort: remotePort)
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = FileHandle.nullDevice
        let errPipe = Pipe()
        proc.standardError = errPipe

        try proc.run()
        lock.lock()
        self.process = proc
        lock.unlock()

        let deadline = Date().addingTimeInterval(timeoutSeconds)
        while Date() < deadline {
            if !proc.isRunning {
                let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
                let msg = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                stop()
                throw SSHTunnelError.exitedEarly(msg.isEmpty ? "exit \(proc.terminationStatus)" : msg)
            }
            if Self.canConnectLoopback(port: localPort) {
                return serverURL
            }
            Thread.sleep(forTimeInterval: 0.1)
        }

        stop()
        throw SSHTunnelError.timedOut("\(sshHost) -> 127.0.0.1:\(remotePort)")
    }

    public func stop() {
        lock.lock()
        let proc = self.process
        self.process = nil
        lock.unlock()

        guard let proc else { return }
        if proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(2.0)
            while proc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
        }
    }

    deinit {
        stop()
    }
}
