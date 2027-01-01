// swiftc ios/HealthBridge/Reconnect.swift ios/Tests/ReconnectTest.swift -o "$TMPDIR/reconnect-test" && "$TMPDIR/reconnect-test"
private actor Attempts {
    var count = 0
    func send() { count += 1 }
    func expect(_ n: Int) { precondition(count == n, "Expected \(n) syncs, got \(count)") }
}

@main
struct ReconnectTest {
    static func main() async throws {
        let calls = Attempts()
        let handler = Reconnect(delays: [.milliseconds(20)]) { await calls.send() }
        await handler.wifiChanged(true)
        await handler.wifiChanged(true)
        await calls.expect(0)
        await handler.wifiChanged(false)
        await handler.finished(transportError: true)
        await handler.wifiChanged(true)
        await handler.wifiChanged(true)
        await calls.expect(1)

        // A failed transport can retry, but only within the budget.
        await handler.finished(transportError: true)
        for _ in 0..<100 where await calls.count == 1 {
            try await Task.sleep(for: .milliseconds(10))
        }
        await calls.expect(2)
        await handler.finished(transportError: true)
        try await Task.sleep(for: .milliseconds(60))
        await calls.expect(2)

        // A response or a lost Wi-Fi path cancels a pending retry.
        await handler.finished(transportError: false)
        await handler.finished(transportError: true)
        await handler.finished(transportError: false)
        await handler.finished(transportError: true)
        await handler.wifiChanged(false)
        try await Task.sleep(for: .milliseconds(60))
        await calls.expect(2)
        await handler.wifiChanged(true)
        await calls.expect(3)
        print("PASS Wi-Fi transitions, bounded retries and cancellation")
    }
}
