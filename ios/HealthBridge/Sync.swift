import Foundation
import UIKit
import HealthKit
import BackgroundTasks
import CryptoKit
import Network

final class Sync: @unchecked Sendable {
    static let shared = Sync()
    static let taskID = (Bundle.main.bundleIdentifier ?? "HealthBridge") + ".refresh"
    static var defaultEndpoint: String { Config.endpoint }
    let store = HKHealthStore()
    private var observersStarted = false
    private let wifi = NWPathMonitor(requiredInterfaceType: .wifi)
    private let reconnect = Reconnect { await Sync.shared.syncOnReconnect() }
    private let jobLock = NSLock()
    private var syncJob: Task<(String, String), Never>?
    private var backfillJob: Task<String, Never>?

    enum ReadError: Error { case locked }

    let sums: [(String, HKQuantityTypeIdentifier, HKUnit)] = [
        ("steps", .stepCount, .count()),
        ("active_kcal", .activeEnergyBurned, .kilocalorie()),
        ("exercise_min", .appleExerciseTime, .minute()),
        ("water_ml", .dietaryWater, .literUnit(with: .milli)),
        ("daylight_min", .timeInDaylight, .minute()),
    ]
    let avgs: [(String, HKQuantityTypeIdentifier)] = [
        ("heart_rate", .heartRate),
        ("resting_hr", .restingHeartRate),
    ]
    /// Daily averages of other discrete measurements: (key, type, unit, scale).
    let extras: [(String, HKQuantityTypeIdentifier, HKUnit, Double)] = [
        ("hrv_sdnn_ms", .heartRateVariabilitySDNN, .secondUnit(with: .milli), 1),
        ("walking_hr_avg", .walkingHeartRateAverage, HKUnit.count().unitDivided(by: .minute()), 1),
        ("spo2_pct", .oxygenSaturation, .percent(), 100),
        ("resp_rate", .respiratoryRate, HKUnit.count().unitDivided(by: .minute()), 1),
        ("vo2max", .vo2Max, HKUnit.literUnit(with: .milli).unitDivided(by: HKUnit.gramUnit(with: .kilo).unitMultiplied(by: .minute())), 1),
        ("bp_sys", .bloodPressureSystolic, .millimeterOfMercury(), 1),
        ("bp_dia", .bloodPressureDiastolic, .millimeterOfMercury(), 1),
        ("weight_kg", .bodyMass, .gramUnit(with: .kilo), 1),
    ]
    /// Workout distance, first one present: walks/runs, rides, swims.
    let distances: [HKQuantityTypeIdentifier] = [.distanceWalkingRunning, .distanceCycling, .distanceSwimming]
    var readTypes: Set<HKObjectType> {
        var s: Set<HKObjectType> = [HKObjectType.workoutType(), HKCategoryType(.sleepAnalysis)]
        for id in distances { s.insert(HKQuantityType(id)) }
        for (_, id, _) in sums { s.insert(HKQuantityType(id)) }
        for (_, id) in avgs { s.insert(HKQuantityType(id)) }
        for (_, id, _, _) in extras { s.insert(HKQuantityType(id)) }
        if #available(iOS 18.0, *) { s.insert(HKSampleType.stateOfMindType()) }
        return s
    }

    /// Minutes asleep for the night that ends on `day` (18:00 the evening before → 12:00),
    /// merging overlapping samples from different sources so nothing is counted twice,
    /// plus when that sleep started and ended (fell asleep / woke up).
    private func sleep(endingOn dayStart: Date) async throws -> [String: Any]? {
        let cal = Calendar.current
        guard let prev = cal.date(byAdding: .day, value: -1, to: dayStart),
              let from = cal.date(bySettingHour: 18, minute: 0, second: 0, of: prev),
              let to = cal.date(bySettingHour: 12, minute: 0, second: 0, of: dayStart) else { return nil }
        let samples: [HKCategorySample] = try await withCheckedThrowingContinuation { c in
            let pred = HKQuery.predicateForSamples(withStart: from, end: to, options: [])
            store.execute(HKSampleQuery(sampleType: HKCategoryType(.sleepAnalysis), predicate: pred, limit: HKObjectQueryNoLimit,
                sortDescriptors: [NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)]) { _, s, e in
                c.resume(with: Result { (try Sync.unlessNoData(s, e) as? [HKCategorySample]) ?? [] }) })
        }
        func merged(_ xs: [HKCategorySample]) -> Double {
            var total = 0.0, curS: Date?, curE: Date?
            for x in xs.sorted(by: { $0.startDate < $1.startDate }) {
                let a = max(x.startDate, from), b = min(x.endDate, to)
                guard b > a else { continue }
                if let e = curE, a <= e { curE = max(e, b) } else {
                    if let s0 = curS, let e = curE { total += e.timeIntervalSince(s0) }
                    curS = a; curE = b
                }
            }
            if let s0 = curS, let e = curE { total += e.timeIntervalSince(s0) }
            return (total / 60).rounded()
        }
        let asleepValues: Set<Int> = [HKCategoryValueSleepAnalysis.asleepUnspecified.rawValue, HKCategoryValueSleepAnalysis.asleepCore.rawValue,
                                      HKCategoryValueSleepAnalysis.asleepDeep.rawValue, HKCategoryValueSleepAnalysis.asleepREM.rawValue]
        let asleep = samples.filter { asleepValues.contains($0.value) }
        guard !asleep.isEmpty else { return nil }
        var out: [String: Any] = ["sleep_min": merged(asleep)]
        let iso = ISO8601DateFormatter(); iso.timeZone = .current
        if let s0 = asleep.map(\.startDate).min() { out["sleep_start"] = iso.string(from: max(s0, from)) }
        if let e0 = asleep.map(\.endDate).max() { out["sleep_end"] = iso.string(from: min(e0, to)) }
        // Times awake between falling asleep and the final wake-up (each merged stretch counts once).
        if let s0 = asleep.map(\.startDate).min(), let e0 = asleep.map(\.endDate).max() {
            let awake = samples.filter { $0.value == HKCategoryValueSleepAnalysis.awake.rawValue && $0.startDate >= s0 && $0.endDate <= e0 }
                .sorted { $0.startDate < $1.startDate }
            var count = 0, lastEnd: Date?
            for a in awake { if let e = lastEnd, a.startDate <= e { lastEnd = max(e, a.endDate) } else { count += 1; lastEnd = a.endDate } }
            out["awake_count"] = Double(count)
            if !awake.isEmpty { out["awake_min"] = merged(awake) }
        }
        let deep = samples.filter { $0.value == HKCategoryValueSleepAnalysis.asleepDeep.rawValue }
        let rem = samples.filter { $0.value == HKCategoryValueSleepAnalysis.asleepREM.rawValue }
        if !deep.isEmpty { out["deep_min"] = merged(deep) }  // omitted when the source has no stage data
        if !rem.isEmpty { out["rem_min"] = merged(rem) }
        return out
    }

    /// Mood entries logged that day (Health → State of Mind): time, momentary or whole-day, valence −1…1.
    private func moods(_ start: Date, _ end: Date) async throws -> [[String: Any]] {
        guard #available(iOS 18.0, *) else { return [] }
        let samples: [HKStateOfMind] = try await withCheckedThrowingContinuation { c in
            let pred = HKQuery.predicateForSamples(withStart: start, end: end, options: .strictStartDate)
            store.execute(HKSampleQuery(sampleType: .stateOfMindType(), predicate: pred, limit: HKObjectQueryNoLimit,
                sortDescriptors: [NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)]) { _, s, e in
                c.resume(with: Result { (try Sync.unlessNoData(s, e) as? [HKStateOfMind]) ?? [] }) })
        }
        let iso = ISO8601DateFormatter(); iso.timeZone = .current
        return samples.map { m in
            ["time": iso.string(from: m.startDate), "kind": m.kind == .dailyMood ? "day" : "moment",
             "valence": (m.valence * 100).rounded() / 100]
        }
    }

    func authorize() async -> String {
        guard HKHealthStore.isHealthDataAvailable() else { return L("Health data is not available on this device", "此设备没有健康数据") }
        do { try await store.requestAuthorization(toShare: shareTypes, read: readTypes); startObservers(); return L("Authorization requested", "已请求授权") }
        catch { return L("Authorization failed: ", "授权失败：") + error.localizedDescription }
    }

    /// Save one glass of water to Health; returns the sample's id so the Today screen can undo it.
    func logWater(ml: Double, at now: Date = Date()) async -> UUID? {
        let sample = HKQuantitySample(type: HKQuantityType(.dietaryWater), quantity: HKQuantity(unit: .literUnit(with: .milli), doubleValue: ml), start: now, end: now)
        do { try await store.save(sample); return sample.uuid } catch { return nil }
    }

    /// Save a momentary mood (valence −1…1) to Health → State of Mind (iOS 18+).
    func logMood(valence: Double, at time: Date = Date()) async -> UUID? {
        guard #available(iOS 18.0, *) else { return nil }
        let m = HKStateOfMind(date: time, kind: .momentaryEmotion, valence: valence, labels: [], associations: [])
        do { try await store.save(m); return m.uuid } catch { return nil }
    }

    /// Undo: delete a sample this app saved earlier.
    func deleteSample(_ id: UUID, kind: String) async {
        let type: HKSampleType
        if kind == "mood" { guard #available(iOS 18.0, *) else { return }; type = .stateOfMindType() } else { type = HKQuantityType(.dietaryWater) }
        let pred = HKQuery.predicateForObject(with: id)
        _ = try? await store.deleteObjects(of: type, predicate: pred)
    }

    var shareTypes: Set<HKSampleType> {
        var s: Set<HKSampleType> = [HKQuantityType(.dietaryWater)]
        if #available(iOS 18.0, *) { s.insert(.stateOfMindType()) }
        return s
    }

    func startObservers() {
        guard !observersStarted else { return }
        observersStarted = true
        wifi.pathUpdateHandler = { [weak self] path in
            let connected = path.status == .satisfied
            Task { await self?.reconnect.wifiChanged(connected) }
        }
        wifi.start(queue: DispatchQueue(label: "HealthBridge.wifi"))
        for t in [HKObjectType.workoutType(), HKQuantityType(.activeEnergyBurned)] as [HKSampleType] {
            let q = HKObserverQuery(sampleType: t, predicate: nil) { _, done, _ in
                Task { await self.run(reason: "observer"); done() }
            }
            store.execute(q)
            store.enableBackgroundDelivery(for: t, frequency: .hourly) { _, _ in }
        }
    }

    static func schedule() {
        let r = BGAppRefreshTaskRequest(identifier: taskID)
        r.earliestBeginDate = Date(timeIntervalSinceNow: 3600)
        try? BGTaskScheduler.shared.submit(r)
    }

    /// A query result, or nil when Health has nothing to give for it (no data, or a type the user hasn't granted,
    /// e.g. one added in a newer version). Any other error (e.g. the phone locked mid-read) throws, so a failed
    /// read is never sent as an empty day.
    static func unlessNoData<T>(_ value: T?, _ error: Error?) throws -> T? {
        if let error {
            let e = error as NSError
            let absent: [HKError.Code] = [.errorNoData, .errorAuthorizationNotDetermined, .errorAuthorizationDenied]
            if e.domain == HKErrorDomain && absent.contains(where: { $0.rawValue == e.code }) { return nil }
            throw error
        }
        return value
    }

    private func stat(_ id: HKQuantityTypeIdentifier, _ opt: HKStatisticsOptions, _ start: Date, _ end: Date) async throws -> HKStatistics? {
        try await withCheckedThrowingContinuation { c in
            let pred = HKQuery.predicateForSamples(withStart: start, end: end, options: .strictStartDate)
            store.execute(HKStatisticsQuery(quantityType: HKQuantityType(id), quantitySamplePredicate: pred, options: opt) { _, s, e in
                c.resume(with: Result { try Sync.unlessNoData(s, e) }) })
        }
    }

    private func workouts(_ start: Date, _ end: Date) async throws -> [HKWorkout] {
        try await withCheckedThrowingContinuation { c in
            let pred = HKQuery.predicateForSamples(withStart: start, end: end, options: .strictStartDate)
            store.execute(HKSampleQuery(sampleType: .workoutType(), predicate: pred, limit: HKObjectQueryNoLimit,
                sortDescriptors: [NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)]) { _, s, e in
                c.resume(with: Result { (try Sync.unlessNoData(s, e) as? [HKWorkout]) ?? [] }) })
        }
    }

    func payload(for day: Date) async throws -> [String: Any] {
        let cal = Calendar.current
        let start = cal.startOfDay(for: day), end = cal.date(byAdding: .day, value: 1, to: start)!
        let iso = ISO8601DateFormatter(); iso.timeZone = .current
        let df = DateFormatter(); df.calendar = Calendar(identifier: .gregorian); df.locale = Locale(identifier: "en_US_POSIX"); df.timeZone = .current; df.dateFormat = "yyyy-MM-dd"
        var p: [String: Any] = ["date": df.string(from: start), "generated_at": iso.string(from: Date())]
        for (k, id, unit) in sums {
            if let v = try await stat(id, .cumulativeSum, start, end)?.sumQuantity()?.doubleValue(for: unit) { p[k] = (v * 10).rounded() / 10 }
        }
        let bpm = HKUnit.count().unitDivided(by: .minute())
        for (k, id) in avgs {
            if let s = try await stat(id, [.discreteAverage, .discreteMax, .discreteMin], start, end) {
                if let v = s.averageQuantity()?.doubleValue(for: bpm) { p[k + "_avg"] = v.rounded() }
                if k == "heart_rate", let v = s.maximumQuantity()?.doubleValue(for: bpm) { p["heart_rate_max"] = v.rounded() }
            }
        }
        for (k, id, unit, scale) in extras {
            if let v = try await stat(id, .discreteAverage, start, end)?.averageQuantity()?.doubleValue(for: unit) { p[k] = (v * scale * 10).rounded() / 10 }
        }
        if let sl = try await sleep(endingOn: start) { for (k, v) in sl { p[k] = v } }
        var ws: [[String: Any]] = []
        for w in try await workouts(start, end) {
            var d: [String: Any] = ["type": w.workoutActivityType.rawValue, "start": iso.string(from: w.startDate),
                                    "end": iso.string(from: w.endDate), "minutes": (w.duration / 6).rounded() / 10]
            if let e = w.statistics(for: HKQuantityType(.activeEnergyBurned))?.sumQuantity() { d["active_kcal"] = e.doubleValue(for: .kilocalorie()).rounded() }
            if let h = w.statistics(for: HKQuantityType(.heartRate)) {
                if let a = h.averageQuantity() { d["hr_avg"] = a.doubleValue(for: bpm).rounded() }
                if let m = h.maximumQuantity() { d["hr_max"] = m.doubleValue(for: bpm).rounded() }
            }
            if let dist = distances.lazy.compactMap({ w.statistics(for: HKQuantityType($0))?.sumQuantity() }).first {
                d["km"] = (dist.doubleValue(for: .meterUnit(with: .kilo)) * 100).rounded() / 100
            }
            ws.append(d)
        }
        p["workouts"] = ws
        for (k, v) in DailyLog.payload(for: start) { p[k] = v }
        let local = DailyLog.unsaved(for: start)
        if local.waterML > 0 { p["water_ml"] = (p["water_ml"] as? Double ?? 0) + local.waterML }
        let ms = (try await moods(start, end) + local.moods).sorted { ($0["time"] as? String ?? "") < ($1["time"] as? String ?? "") }
        if !ms.isEmpty { p["moods"] = ms }
        return p
    }

    /// Days since the oldest step sample in Health (first day of any recorded data).
    func daysOfHistory() async -> Int {
        let first: Date? = await withCheckedContinuation { c in
            store.execute(HKSampleQuery(sampleType: HKQuantityType(.stepCount), predicate: nil, limit: 1,
                sortDescriptors: [NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)]) { _, s, _ in
                c.resume(returning: s?.first?.startDate) })
        }
        guard let first else { return 0 }
        return Calendar.current.dateComponents([.day], from: Calendar.current.startOfDay(for: first), to: Date()).day ?? 0
    }

    /// Await a shared job; cancelling the caller (e.g. an expiring background task) cancels the job.
    private func join<T>(_ job: Task<T, Never>) async -> T {
        await withTaskCancellationHandler { await job.value } onCancel: { job.cancel() }
    }

    /// Read the days `back` ... `end` days before `now`, oldest first. Throws instead of returning empty days
    /// when Health can't be read: the phone is locked (before or during the read) or a query failed.
    private func readDays(from back: Int, to end: Int, now: Date) async throws -> [[String: Any]] {
        guard await MainActor.run(body: { UIApplication.shared.isProtectedDataAvailable }) else { throw ReadError.locked }
        var days: [[String: Any]] = []
        for b in stride(from: back, through: end, by: -1) {
            if let d = Calendar.current.date(byAdding: .day, value: -b, to: now) { days.append(try await payload(for: d)) }
        }
        guard await MainActor.run(body: { UIApplication.shared.isProtectedDataAvailable }) else { throw ReadError.locked }
        return days
    }

    static func readFailure(_ error: Error) -> String {
        let e = error as NSError
        if error is ReadError || (e.domain == HKErrorDomain && e.code == HKError.Code.errorDatabaseInaccessible.rawValue) {
            return L("Phone locked, Health unreadable; will sync after unlock", "手机锁着，读不到健康数据；解锁后再同步")
        }
        return L("Couldn't read Health, nothing sent: ", "读取健康数据失败，未发送：") + error.localizedDescription
    }

    /// Send history in 30-day chunks, oldest first. Waits for a sync in flight, and syncs triggered meanwhile
    /// return at once, so two sends never race on the Mac.
    func backfill(days total: Int, progress: @escaping (String) -> Void) async -> String {
        let job: Task<String, Never>? = jobLock.withLock {
            guard backfillJob == nil else { return nil }
            let pending = syncJob
            let t = Task<String, Never> {
                _ = await pending?.value
                let r = await self.backfillNow(days: total, progress: progress)
                self.jobLock.withLock { self.backfillJob = nil }
                return r
            }
            backfillJob = t
            return t
        }
        guard let job else { return L("Backfill already running", "历史补传已在进行") }
        return await join(job)
    }

    private func backfillNow(days total: Int, progress: @escaping (String) -> Void) async -> String {
        let anchor = Date()  // fixed for the whole backfill so crossing midnight leaves no gap
        var offset = total
        while offset >= 0 {
            if Task.isCancelled { return L("Backfill stopped", "补传中断") }
            let chunkEnd = max(offset - 29, 0)
            let (r, ok) = await runRange(from: offset, to: chunkEnd, anchor: anchor)
            progress(L("Backfilling: \(chunkEnd) days left… ", "补传中：还剩 \(chunkEnd) 天… ") + r)
            if !ok { return L("Backfill stopped: ", "补传中断：") + r }
            offset = chunkEnd - 1
        }
        return L("Backfill complete (\(total) days)", "历史补传完成（\(total) 天）")
    }

    private func runRange(from back: Int, to end: Int, anchor now: Date) async -> (String, Bool) {
        let days: [[String: Any]]
        do { days = try await readDays(from: back, to: end, now: now) } catch { return (Sync.readFailure(error), false) }
        let r = await send(days: days, reason: "backfill")
        return (r.status, r.delivery == .success || r.delivery == .empty)
    }

    /// Last time the Mac accepted a sync; the next run resends every day since then, so a failed send heals itself.
    static var lastOK: Date? {
        get { UserDefaults.standard.object(forKey: "lastOK") as? Date }
        set { UserDefaults.standard.set(newValue, forKey: "lastOK") }
    }

    private static var endpoint: String {
        let saved = UserDefaults.standard.string(forKey: "endpoint")?.trimmingCharacters(in: .whitespaces) ?? ""
        return saved.isEmpty ? defaultEndpoint : saved
    }

    private static func paired(_ address: String) -> Bool {
        if let confirmed = UserDefaults.standard.string(forKey: "confirmedEndpoint") { return confirmed == address }
        return lastOK != nil && address == defaultEndpoint  // upgrades from before we saved the address
    }

    private func syncOnReconnect() async {
        guard Sync.paired(Sync.endpoint) else { return }
        // Joining a send that started offline could swallow the only reconnect event.
        let last = Sync.lastOK
        let (running, history) = jobLock.withLock { (syncJob, backfillJob) }
        _ = await running?.value
        _ = await history?.value
        guard Sync.lastOK == last, !Task.isCancelled else { return }
        await run(reason: "reconnect")
    }

    /// Days to resend: at least 2, back to the day of the last accepted sync, at most 60.
    func catchUpDays(now: Date = Date()) -> Int {
        guard let last = Sync.lastOK else { return 2 }
        let cal = Calendar.current
        let gap = cal.dateComponents([.day], from: cal.startOfDay(for: last), to: cal.startOfDay(for: now)).day ?? 0
        return min(max(2, gap), 60)
    }

    /// Triggers overlap (unlock + open, two observers): one that arrives while a sync is in flight joins it
    /// instead of sending in parallel, since parallel sends race each other on the Mac.
    @discardableResult
    func run(reason: String, daysBack: Int? = nil) async -> (String, String) {
        let job: Task<(String, String), Never>? = jobLock.withLock {
            if backfillJob != nil { return nil }
            if let running = syncJob { return running }
            let t = Task<(String, String), Never> {
                let r = await self.runNow(reason: reason, daysBack: daysBack)
                self.jobLock.withLock { self.syncJob = nil }
                return r
            }
            syncJob = t
            return t
        }
        guard let job else { return (L("Backfill in progress; it includes today", "历史补传进行中，已包含今天"), "") }
        return await join(job)
    }

    private func runNow(reason: String, daysBack: Int?) async -> (String, String) {
        // Health data is encrypted while the phone is locked: queries fail, and sending the result would
        // overwrite good days on the Mac with empty ones. readDays throws instead.
        let now = Date()
        let back = daysBack ?? catchUpDays(now: now)
        let days: [[String: Any]]
        do { days = try await readDays(from: back, to: 0, now: now) } catch { return (Sync.readFailure(error), "") }
        let r = await send(days: days, reason: reason)
        // A quick log only sends today. It must not skip the offline gap on reconnect.
        if r.delivery == .success && daysBack == nil { Sync.lastOK = now }
        let retry = r.delivery == .unreachable && !Task.isCancelled && Sync.paired(Sync.endpoint)
        if daysBack == nil || retry { await reconnect.finished(transportError: retry) }
        UserDefaults.standard.set(r.status, forKey: "lastStatus")
        return (r.status, r.json)
    }

    enum Delivery { case success, empty, unreachable, failed }
    struct SendResult { let status: String; let json: String; var delivery: Delivery = .failed }

    func send(days: [[String: Any]], reason: String) async -> SendResult {
        let sentAt = Int(Date().timeIntervalSince1970)
        let body: [String: Any] = ["source": "HealthBridge", "reason": reason, "sent_at": sentAt, "days": days]
        guard let data = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys, .prettyPrinted]) else { return SendResult(status: L("Encoding failed", "编码失败"), json: "") }
        let text = String(data: data, encoding: .utf8) ?? ""
        let address = Sync.endpoint
        guard let url = URL(string: address), url.host != nil, reason != "reconnect" || Sync.paired(address) else {
            return SendResult(status: L("Invalid or unconfirmed receiver address", "接收地址无效或未确认"), json: text)
        }
        let secret = Config.secret
        let key = SymmetricKey(data: SHA256.hash(data: Data(secret.utf8)))
        guard let sealed = try? AES.GCM.seal(data, using: key).combined else { return SendResult(status: L("Encryption failed", "加密失败"), json: text) }
        // Authenticate the start separately so the Mac can recognize a truncated upload.
        let aad = Data("HealthBridge:start:\(sealed.count)".utf8)
        let start = try? JSONSerialization.data(withJSONObject: ["sent_at": sentAt, "reason": reason])
        let marker = start.flatMap { try? AES.GCM.seal($0, using: key, authenticating: aad).combined }
        var urls = [url]
        if reason != "reconnect" || address == Sync.defaultEndpoint,
           let ip = Config.fallbackHost, let fb = URL(string: "http://\(ip):\(Config.port)/health"), fb != url {
            urls.append(fb)
        }
        var lastError = ""
        for u in urls {
            var req = URLRequest(url: u); req.httpMethod = "POST"; req.httpBody = sealed
            req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type"); req.timeoutInterval = 10
            req.setValue(marker?.base64EncodedString(), forHTTPHeaderField: "X-HealthBridge-Start")
            do {
                let (reply, resp) = try await URLSession.shared.data(for: req)
                let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
                if code == 200 {
                    // Only the receiver holding the secret can produce this ack; any other 200 is not a delivery.
                    guard let ack = Sync.confirmation(reply, sentAt: sentAt, key: key) else {
                        return SendResult(status: L("Unconfirmed answer from ", "回复无法确认，来自 ") + (u.host ?? "")
                            + L(" (not your receiver, or it runs an older HealthBridge)", "（不是你的接收端，或 Mac 端版本过旧）"), json: text)
                    }
                    // A fallback reply confirms the configured Mac, never an edited address.
                    UserDefaults.standard.set(u == url ? address : Sync.defaultEndpoint, forKey: "confirmedEndpoint")
                    if ack == .empty {
                        return SendResult(status: L("Empty batch received", "接收端收到空批"), json: text, delivery: .empty)
                    }
                    return SendResult(status: L("Sent ", "已发送 ") + "\(Date().formatted(date: .omitted, time: .shortened)) (\(u.host ?? ""))", json: text, delivery: .success)
                }
                return SendResult(status: L("Mac answered ", "Mac 返回 ") + "\(code) (\(u.host ?? ""))", json: text)  // got an answer: never retry elsewhere
            } catch { lastError = L("Send failed ", "发送失败 ") + "(\(u.host ?? "")): \(error.localizedDescription)" }
        }
        return SendResult(status: lastError, json: text, delivery: .unreachable)
    }

    static func confirmation(_ reply: Data, sentAt: Int, key: SymmetricKey) -> Delivery? {
        guard let box = try? AES.GCM.SealedBox(combined: reply),
              let plain = try? AES.GCM.open(box, using: key),
              let obj = try? JSONSerialization.jsonObject(with: plain) as? [String: Any],
              let ack = obj["ack"] as? Int, ack == sentAt else { return nil }
        return obj["empty"] as? Bool == true ? .empty : .success
    }
}

/// Pick English or Chinese by the phone's preferred language.
func L(_ en: String, _ zh: String) -> String {
    (Locale.preferredLanguages.first ?? "").hasPrefix("zh") ? zh : en
}
