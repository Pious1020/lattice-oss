import Foundation

private actor RuntimeEventMailbox {
    private static let capacity = 4_096
    private static let maximumRustDrain = 2_048

    private var events: [RoutedBridgeEvent] = []
    private var waiter: CheckedContinuation<RoutedBridgeEvent?, Never>?
    private var finished = false

    func canAcceptRustDrain() -> Bool {
        finished || events.count <= Self.capacity - Self.maximumRustDrain
    }

    func enqueue(_ event: RoutedBridgeEvent) -> Bool {
        guard !finished else { return true }
        if let waiter {
            self.waiter = nil
            waiter.resume(returning: event)
            return true
        }

        if let key = event.mailboxReplacementKey,
           let existing = events.firstIndex(where: { $0.mailboxReplacementKey == key })
        {
            events[existing] = event
            return true
        }
        if events.count >= Self.capacity,
           let replaceable = events.firstIndex(where: { $0.mailboxReplacementKey != nil })
        {
            events.remove(at: replaceable)
        }
        guard events.count < Self.capacity else { return false }
        events.append(event)
        return true
    }

    func next() async -> RoutedBridgeEvent? {
        if !events.isEmpty { return events.removeFirst() }
        if finished { return nil }
        return await withCheckedContinuation { continuation in
            waiter = continuation
        }
    }

    func finish() {
        guard !finished else { return }
        finished = true
        events.removeAll(keepingCapacity: false)
        waiter?.resume(returning: nil)
        waiter = nil
    }
}

private extension RoutedBridgeEvent {
    var mailboxReplacementKey: String? {
        let suffix: String?
        switch event {
        case .backendStatus:
            suffix = "backend"
        case .runsLoaded:
            suffix = "runs"
        case let .submission(status) where !Self.isTerminal(status.status):
            suffix = "submission:\(status.submissionID ?? status.runID ?? requestID)"
        case .editTargets:
            // Correlated read replies must retain request identity. Coalescing
            // can otherwise let an obsolete completion replace the latest one
            // before WorkspaceStore gets a chance to reject it.
            suffix = nil
        default:
            suffix = nil
        }
        return suffix.map { "\(workspaceID):\($0)" }
    }

    private static func isTerminal(_ status: String) -> Bool {
        ["finished", "error", "failed", "partial", "refused"].contains(status.lowercased())
    }
}

actor RuntimeService: RuntimeServing {
    static let shared = RuntimeService()

    private struct Subscriber {
        let workspaceID: String
        let mailbox: RuntimeEventMailbox
    }

    private var handle: OpaquePointer?
    private var activeBaseURL: URL?
    private var subscribers: [UUID: Subscriber] = [:]
    private var drainTask: Task<Void, Never>?
    private var isShuttingDown = false

    func connect(baseURL: URL, workspaceID: String) throws -> RuntimeConnection {
        guard !isShuttingDown else { throw RuntimeServiceError.unavailable }
        if let activeBaseURL, activeBaseURL != baseURL {
            throw RuntimeServiceError.incompatibleBaseURL(
                active: activeBaseURL.absoluteString,
                requested: baseURL.absoluteString
            )
        }
        let bridgeVersion = try ensureRuntime(baseURL: baseURL)
        let subscriberID = UUID()
        let mailbox = RuntimeEventMailbox()
        let stream = AsyncStream<RoutedBridgeEvent>(
            unfolding: { await mailbox.next() },
            onCancel: { [weak self] in
                Task { await self?.disconnect(subscriberID: subscriberID) }
            }
        )
        subscribers[subscriberID] = Subscriber(workspaceID: workspaceID, mailbox: mailbox)
        startDrainingIfNeeded()
        return RuntimeConnection(
            subscriberID: subscriberID,
            events: stream,
            bridgeVersion: bridgeVersion
        )
    }

    func disconnect(subscriberID: UUID) async {
        guard let subscriber = subscribers.removeValue(forKey: subscriberID) else { return }
        await subscriber.mailbox.finish()
    }

    func closeWorkspace(workspaceID: String) async throws {
        var latestError: Error = RuntimeServiceError.unavailable
        for attempt in 0..<8 {
            do {
                try send(BridgeCommandEnvelope(
                    workspaceID: workspaceID,
                    requestID: UUID().uuidString,
                    type: "close_workspace",
                    payload: .object([:])
                ))
                return
            } catch {
                latestError = error
                guard attempt < 7, !isShuttingDown else { break }
                // A close can be rejected only before Rust cleanup when its
                // authoritative event queue is under pressure. Drain after the
                // closing subscriber is detached, then retry without pretending
                // cleanup occurred.
                await drainAndBroadcast()
                try? await Task.sleep(for: .milliseconds(25))
            }
        }
        throw latestError
    }

    func send(_ command: BridgeCommandEnvelope) throws {
        guard let handle, !isShuttingDown else {
            throw RuntimeServiceError.unavailable
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        let data = try encoder.encode(command)
        guard let json = String(data: data, encoding: .utf8) else {
            throw RuntimeServiceError.commandFailed("The command was not valid UTF-8.")
        }

        var errorPointer: UnsafeMutablePointer<CChar>?
        let sent = json.withCString { commandPointer in
            lattice_runtime_send_json(handle, commandPointer, &errorPointer)
        }
        guard sent else {
            throw RuntimeServiceError.commandFailed(takeBridgeError(&errorPointer))
        }
        if errorPointer != nil {
            lattice_string_free(errorPointer)
        }
    }

    func stageTransfer(data: Data, displayName: String, workspaceID: String) throws -> UInt64 {
        guard let handle, !isShuttingDown else {
            throw RuntimeServiceError.unavailable
        }
        var errorPointer: UnsafeMutablePointer<CChar>?
        let transferID = data.withUnsafeBytes { bytes in
            workspaceID.withCString { workspacePointer in
                displayName.withCString { namePointer in
                    lattice_runtime_stage_transfer_for_workspace(
                        handle,
                        workspacePointer,
                        bytes.bindMemory(to: UInt8.self).baseAddress,
                        bytes.count,
                        namePointer,
                        &errorPointer
                    )
                }
            }
        }
        guard transferID != 0 else {
            throw RuntimeServiceError.transferFailed(takeBridgeError(&errorPointer))
        }
        if errorPointer != nil {
            lattice_string_free(errorPointer)
        }
        return transferID
    }

    func takeTransfer(id: UInt64) throws -> Data {
        guard let handle, !isShuttingDown else {
            throw RuntimeServiceError.unavailable
        }
        var errorPointer: UnsafeMutablePointer<CChar>?
        guard let transfer = lattice_runtime_take_transfer(handle, id, &errorPointer) else {
            throw RuntimeServiceError.transferFailed(takeBridgeError(&errorPointer))
        }
        defer { lattice_byte_transfer_destroy(transfer) }
        let count = lattice_byte_transfer_length(transfer)
        guard count == 0 || lattice_byte_transfer_data(transfer) != nil else {
            throw RuntimeServiceError.transferFailed("The runtime returned an invalid byte buffer.")
        }
        guard count > 0, let pointer = lattice_byte_transfer_data(transfer) else {
            return Data()
        }
        return Data(bytes: pointer, count: count)
    }

    func discardTransfer(id: UInt64) {
        guard let handle, !isShuttingDown else { return }
        _ = lattice_runtime_discard_transfer(handle, id)
    }

    func shutdown(timeoutMilliseconds: UInt32 = 5_000) async throws {
        guard let runtime = handle else { return }
        isShuttingDown = true
        let activeDrainTask = drainTask
        activeDrainTask?.cancel()
        drainTask = nil
        await activeDrainTask?.value

        for subscriber in subscribers.values {
            await subscriber.mailbox.finish()
        }
        subscribers.removeAll()

        var errorPointer: UnsafeMutablePointer<CChar>?
        let stopped = lattice_runtime_shutdown(runtime, timeoutMilliseconds, &errorPointer)
        let message = stopped ? nil : takeBridgeError(&errorPointer)
        lattice_runtime_destroy(runtime)
        handle = nil
        activeBaseURL = nil
        isShuttingDown = false

        if let message {
            throw RuntimeServiceError.shutdownFailed(message)
        }
        if errorPointer != nil {
            lattice_string_free(errorPointer)
        }
    }

    private func ensureRuntime(baseURL: URL) throws -> String {
        if handle != nil {
            return bridgeVersion
        }
        var errorPointer: UnsafeMutablePointer<CChar>?
        let runtime = baseURL.absoluteString.withCString { baseURLPointer in
            lattice_runtime_create_with_protocol(
                baseURLPointer,
                UInt32(BridgeCommandEnvelope.protocolVersion),
                &errorPointer
            )
        }
        guard let runtime else {
            throw RuntimeServiceError.creationFailed(takeBridgeError(&errorPointer))
        }
        handle = runtime
        activeBaseURL = baseURL
        return bridgeVersion
    }

    private var bridgeVersion: String {
        guard let pointer = lattice_bridge_version() else { return "unknown" }
        return String(cString: pointer)
    }

    private func startDrainingIfNeeded() {
        guard drainTask == nil else { return }
        drainTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.drainAndBroadcast()
                do {
                    try await Task.sleep(for: .milliseconds(250))
                } catch {
                    return
                }
            }
        }
    }

    private func drainAndBroadcast() async {
        for subscriber in subscribers.values where !(await subscriber.mailbox.canAcceptRustDrain()) {
            // Leave the bounded authoritative Rust queue untouched until every
            // window has room for a complete drain. Rust then coalesces only
            // replaceable progress and reserves terminal/error capacity.
            return
        }
        guard let handle, !isShuttingDown else { return }
        guard let rawPointer = lattice_runtime_drain_events_json(handle) else {
            await broadcastProtocolDiagnostic("The runtime returned no event array.")
            return
        }
        let raw = String(cString: rawPointer)
        lattice_string_free(rawPointer)
        guard let data = raw.data(using: .utf8) else {
            await broadcastProtocolDiagnostic("The runtime event array was not UTF-8.")
            return
        }
        do {
            let envelopes = try JSONDecoder().decode([RawBridgeEventEnvelope].self, from: data)
            for envelope in envelopes {
                guard !Task.isCancelled, !isShuttingDown else { return }
                await broadcast(envelope.typed())
            }
        } catch {
            await broadcastProtocolDiagnostic(String(describing: error))
        }
    }

    private func broadcast(_ routed: RoutedBridgeEvent) async {
        for subscriber in subscribers.values where
            routed.workspaceID.isEmpty || subscriber.workspaceID == routed.workspaceID
        {
            if !(await subscriber.mailbox.enqueue(routed)) {
                // This cannot occur after the complete-drain capacity check;
                // preserve an explicit diagnostic if invariants change.
                _ = await subscriber.mailbox.enqueue(RoutedBridgeEvent(
                    workspaceID: subscriber.workspaceID,
                    requestID: routed.requestID,
                    event: .operationFailed(
                        operation: "event queue",
                        submissionID: nil,
                        runID: nil,
                        retryAvailable: nil,
                        message: "The window event queue reached its bounded capacity. Refresh to reconcile server state."
                    )
                ))
            }
        }
    }

    private func broadcastProtocolDiagnostic(_ message: String) async {
        let diagnostic = BridgeEvent.diagnostic(BridgeDiagnostic(
            eventType: "protocol_decode",
            message: RawBridgeEventEnvelope.scrubbed(message),
            rawPayload: nil
        ))
        for subscriber in subscribers.values {
            _ = await subscriber.mailbox.enqueue(RoutedBridgeEvent(
                workspaceID: subscriber.workspaceID,
                requestID: "",
                event: diagnostic
            ))
        }
    }

    private func takeBridgeError(_ pointer: inout UnsafeMutablePointer<CChar>?) -> String {
        guard let value = pointer else { return "No diagnostic was provided." }
        pointer = nil
        let message = String(cString: value)
        lattice_string_free(value)
        return RawBridgeEventEnvelope.scrubbed(message)
    }
}
