/// Ignore the initial Wi-Fi snapshot and repeated notifications. A waking Mac can
/// lag behind Wi-Fi, so also retry a failed transport a few times while online.
actor Reconnect {
    private let delays: [Duration]
    private let sync: @Sendable () async -> Void
    private var online: Bool?
    private var attempt = 0
    private var pending: Task<Void, Never>?

    init(delays: [Duration] = [.seconds(5), .seconds(30), .seconds(120)],
         sync: @escaping @Sendable () async -> Void) {
        self.delays = delays
        self.sync = sync
    }

    func wifiChanged(_ connected: Bool) async {
        guard connected != online else { return }
        let restored = online == false && connected
        online = connected
        pending?.cancel()
        attempt = 0
        if restored { await sync() }
    }

    func finished(transportError: Bool) {
        pending?.cancel()
        guard online == true, transportError else { attempt = 0; return }
        guard attempt < delays.count else { return }
        let delay = delays[attempt]
        attempt += 1
        pending = Task {
            do { try await Task.sleep(for: delay) } catch { return }
            guard !Task.isCancelled else { return }
            pending = nil
            await sync()
        }
    }
}
