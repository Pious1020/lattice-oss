import Foundation

struct RuntimeConnection: Sendable {
    let subscriberID: UUID
    let events: AsyncStream<RoutedBridgeEvent>
    let bridgeVersion: String
}

protocol RuntimeServing: Sendable {
    func connect(baseURL: URL, workspaceID: String) async throws -> RuntimeConnection
    func disconnect(subscriberID: UUID) async
    func closeWorkspace(workspaceID: String) async throws
    func send(_ command: BridgeCommandEnvelope) async throws
    func stageTransfer(data: Data, displayName: String, workspaceID: String) async throws -> UInt64
    func takeTransfer(id: UInt64) async throws -> Data
    func discardTransfer(id: UInt64) async
}

extension RuntimeServing {
    func closeWorkspace(workspaceID: String) async throws {
        try await send(BridgeCommandEnvelope(
            workspaceID: workspaceID,
            requestID: UUID().uuidString,
            type: "close_workspace",
            payload: .object([:])
        ))
    }
}

enum RuntimeServiceError: LocalizedError, Sendable {
    case invalidBaseURL(String)
    case incompatibleBaseURL(active: String, requested: String)
    case creationFailed(String)
    case commandFailed(String)
    case transferFailed(String)
    case protocolDecodeFailed(String)
    case shutdownFailed(String)
    case unavailable

    var errorDescription: String? {
        switch self {
        case let .invalidBaseURL(message): message
        case let .incompatibleBaseURL(active, requested):
            "Lattice is already connected to \(active). Close its windows before using \(requested)."
        case let .creationFailed(message): "The local runtime could not start. \(message)"
        case let .commandFailed(message): "The requested operation could not start. \(message)"
        case let .transferFailed(message): "The file transfer could not be completed. \(message)"
        case let .protocolDecodeFailed(message): "The runtime returned an unreadable event. \(message)"
        case let .shutdownFailed(message): "The local runtime did not shut down cleanly. \(message)"
        case .unavailable: "The local runtime is not available."
        }
    }
}

enum RuntimeEndpoint {
    static let defaultsKey = "Lattice.APIBaseURL"
    static let fallback = "http://127.0.0.1:8000"

    static func resolve(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        defaults: UserDefaults = .standard
    ) throws -> URL {
        let raw = environment["LATTICE_API_BASE_URL"]
            ?? defaults.string(forKey: defaultsKey)
            ?? fallback
        return try validate(raw)
    }

    static func validate(_ raw: String) throws -> URL {
        guard
            let components = URLComponents(string: raw),
            let scheme = components.scheme?.lowercased(),
            ["http", "https"].contains(scheme),
            let host = components.host,
            !host.isEmpty,
            components.user == nil,
            components.password == nil,
            components.query == nil,
            components.fragment == nil,
            let url = components.url
        else {
            throw RuntimeServiceError.invalidBaseURL(
                "Use an HTTP or HTTPS server URL without credentials, a query, or a fragment."
            )
        }

        let loopbackHosts = Set(["localhost", "127.0.0.1", "::1", "[::1]"])
        if scheme == "http" && !loopbackHosts.contains(host.lowercased()) {
            throw RuntimeServiceError.invalidBaseURL(
                "Unencrypted HTTP is allowed only for a loopback server. Use HTTPS for another host."
            )
        }
        return url
    }

    static func save(_ raw: String, defaults: UserDefaults = .standard) throws {
        let url = try validate(raw)
        defaults.set(url.absoluteString, forKey: defaultsKey)
    }
}
