// Exercise the separate guest-to-host and host-to-guest VZ socket paths.
import Darwin
import Foundation
import Virtualization

enum VSockProbeError: Error {
    case socketOption(Int32)
    case shutdown(Int32)
    case missingGuestConnection
    case oversizedPayload
    case unexpectedPayload(Data)
}

@MainActor
final class VSockProbe: NSObject, @preconcurrency VZVirtioSocketListenerDelegate {
    private static let hostPort: UInt32 = 18080
    private static let guestPort: UInt32 = 18081
    private let device: VZVirtioSocketDevice
    private let probeID: String
    private let listener = VZVirtioSocketListener()
    private let incoming = AsyncStream<VZVirtioSocketConnection>.makeStream(bufferingPolicy: .bufferingOldest(1))

    init(on device: VZVirtioSocketDevice, probeID: String) {
        self.device = device
        self.probeID = probeID
        super.init()
        listener.delegate = self
        device.setSocketListener(listener, forPort: Self.hostPort)
    }

    func close() {
        device.removeSocketListener(forPort: Self.hostPort)
    }

    func run() async throws {
        let deadline = Task {
            try await Task.sleep(for: .seconds(10))
            incoming.continuation.finish()
        }
        defer { deadline.cancel() }

        var iterator = incoming.stream.makeAsyncIterator()
        guard let guest = await iterator.next() else { throw VSockProbeError.missingGuestConnection }
        defer { guest.close() }
        let fromGuest = try readToEOF(guest)
        let expected = Data([0, 255]) + Data("kata-to-mac:\(probeID)\n".utf8)
        guard fromGuest == expected else { throw VSockProbeError.unexpectedPayload(fromGuest) }
        try writeAndFinish(fromGuest, to: guest)
        print("guest -> host port \(Self.hostPort): binary payload and guest half-close passed")

        let toGuest = try await device.connect(toPort: Self.guestPort)
        defer { toGuest.close() }
        let hostPayload = Data([255, 0]) + Data("mac-to-kata:\(probeID)\n".utf8)
        try writeAndFinish(hostPayload, to: toGuest)
        let echoed = try readToEOF(toGuest)
        guard echoed == hostPayload else { throw VSockProbeError.unexpectedPayload(echoed) }
        print("host -> guest port \(Self.guestPort): binary echo and host half-close passed (probe \(probeID))")
    }

    func listener(
        _ listener: VZVirtioSocketListener,
        shouldAcceptNewConnection connection: VZVirtioSocketConnection,
        from socketDevice: VZVirtioSocketDevice
    ) -> Bool {
        guard case .enqueued = incoming.continuation.yield(connection) else { return false }
        incoming.continuation.finish()
        return true
    }

    private func readToEOF(_ connection: VZVirtioSocketConnection) throws -> Data {
        let descriptor = connection.fileDescriptor
        var timeout = timeval(tv_sec: 4, tv_usec: 0)
        guard setsockopt(descriptor, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size)) == 0 else {
            throw VSockProbeError.socketOption(errno)
        }
        let file = FileHandle(fileDescriptor: descriptor, closeOnDealloc: false)
        var data = Data()
        while let chunk = try file.read(upToCount: 256), !chunk.isEmpty {
            data.append(chunk)
            guard data.count <= 1024 else { throw VSockProbeError.oversizedPayload }
        }
        return data
    }

    private func writeAndFinish(_ data: Data, to connection: VZVirtioSocketConnection) throws {
        let descriptor = connection.fileDescriptor
        let file = FileHandle(fileDescriptor: descriptor, closeOnDealloc: false)
        try file.write(contentsOf: data)
        guard shutdown(descriptor, SHUT_WR) == 0 else { throw VSockProbeError.shutdown(errno) }
    }
}
