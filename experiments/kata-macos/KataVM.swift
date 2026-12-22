// Boot the stock Kata guest on Apple Virtualization and give a local client its agent's vsock stream.
import Darwin
import Foundation
import Virtualization

enum ProbeError: Error {
    case usage
    case missingSocketDevice
    case agentUnavailable
    case clientExited(Int32)
}

@main
struct KataVM {
    @MainActor
    static func main() async {
        do {
            try await run()
        } catch {
            FileHandle.standardError.write(Data("kata-vm: \(error)\n".utf8))
            exit(EXIT_FAILURE)
        }
    }

    @MainActor
    static func run() async throws {
        var arguments = CommandLine.arguments
        let probeVSock = arguments.dropFirst().first == "--vsock"
        if probeVSock {
            arguments.remove(at: 1)
        }
        guard arguments.count >= 5 else {
            FileHandle.standardError.write(Data("usage: kata-vm [--vsock] KERNEL WRITABLE_DISK SERIAL_LOG CLIENT [ARGS...]\n".utf8))
            throw ProbeError.usage
        }

        let serialURL = URL(fileURLWithPath: arguments[3])
        try Data().write(to: serialURL)
        let serialLog = try FileHandle(forWritingTo: serialURL)
        defer { try? serialLog.close() }

        let configuration = VZVirtualMachineConfiguration()
        configuration.cpuCount = 2
        configuration.memorySize = 512 * 1024 * 1024
        let loader = VZLinuxBootLoader(kernelURL: URL(fileURLWithPath: arguments[1]))
        loader.commandLine = "root=/dev/vda1 rootwait rw console=hvc0 cgroup_no_v1=all systemd.unified_cgroup_hierarchy=1 agent.log=warn"
        configuration.bootLoader = loader
        let disk = try VZDiskImageStorageDeviceAttachment(
            url: URL(fileURLWithPath: arguments[2]), readOnly: false)
        configuration.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: disk)]
        let console = VZVirtioConsoleDeviceSerialPortConfiguration()
        console.attachment = VZFileHandleSerialPortAttachment(
            fileHandleForReading: nil, fileHandleForWriting: serialLog)
        configuration.serialPorts = [console]
        configuration.socketDevices = [VZVirtioSocketDeviceConfiguration()]
        try configuration.validate()

        let vm = VZVirtualMachine(configuration: configuration)
        try await vm.start()
        do {
            guard let socket = vm.socketDevices.first as? VZVirtioSocketDevice else {
                throw ProbeError.missingSocketDevice
            }
            let connection = try await connectToAgent(socket)
            defer { connection.close() }
            if probeVSock {
                let probeID = UUID().uuidString
                let probe = VSockProbe(on: socket, probeID: probeID)
                defer { probe.close() }
                let clientArguments = arguments + [probeID]
                async let client = runClient(clientArguments, connection: connection)
                try await probe.run()
                try await client
            } else {
                try await runClient(arguments, connection: connection)
            }
        } catch {
            try? await vm.stop()
            throw error
        }
        try await vm.stop()
    }

    @MainActor
    static func connectToAgent(_ socket: VZVirtioSocketDevice) async throws -> VZVirtioSocketConnection {
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(10)
        repeat {
            if let connection = try? await socket.connect(toPort: 1024) {
                return connection
            }
            try await clock.sleep(for: .milliseconds(50))
        } while clock.now < deadline
        throw ProbeError.agentUnavailable
    }

    static func runClient(_ arguments: [String], connection: VZVirtioSocketConnection) async throws {
        let stream = FileHandle(fileDescriptor: connection.fileDescriptor, closeOnDealloc: false)
        let client = Process()
        client.executableURL = URL(fileURLWithPath: arguments[4])
        client.arguments = Array(arguments.dropFirst(5))
        client.standardInput = stream
        client.standardOutput = stream
        client.standardError = FileHandle.standardError
        let status = try await withCheckedThrowingContinuation { (completion: CheckedContinuation<Int32, Error>) in
            client.terminationHandler = { completion.resume(returning: $0.terminationStatus) }
            do {
                try client.run()
            } catch {
                completion.resume(throwing: error)
            }
        }
        guard status == 0 else { throw ProbeError.clientExited(status) }
    }
}
