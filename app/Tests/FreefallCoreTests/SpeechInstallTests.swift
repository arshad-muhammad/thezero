import Testing
@testable import FreefallCore

/// Mutating calls, for #expect (which cannot call one on a value).
private func begin(_ s: inout SpeechInstall, _ id: String) -> Bool { s.begin(id) }
private func ended(_ s: inout SpeechInstall) -> String? { s.ended() }

/// The on-device speech installer's states, fed with the lines the brain's
/// `speech-model` command prints. No model, no download.
@Suite struct SpeechInstallTests {
    @Test func nothingDownloadsUntilPickedThenProgressThenReady() {
        var s = SpeechInstall()
        #expect(s.working == nil)
        for m in LocalSpeechModel.all { s.status(line: "\(m.id) missing") }
        #expect(s.installed.isEmpty)
        #expect(s.state("tinyasr:en-es-it-pt") == .missing)

        #expect(begin(&s, "tinyasr:en-es-it-pt"))
        #expect(s.progress("tinyasr:en-es-it-pt") == 0)
        #expect(!begin(&s, "tinyasr:en-ru-uk"))  // one at a time
        s.install(line: "progress 0.25")
        s.install(line: "progress 0.68")
        s.install(line: "progress 0.5")  // never goes back
        #expect(s.progress("tinyasr:en-es-it-pt") == 0.68)
        s.status(line: "tinyasr:en-es-it-pt missing")  // a status refresh does not reset a running download
        #expect(s.progress("tinyasr:en-es-it-pt") == 0.68)
        s.install(line: "ready")
        #expect(ended(&s) == "tinyasr:en-es-it-pt")
        #expect(s.working == nil)
        #expect(s.installed == ["tinyasr:en-es-it-pt"])
        #expect(!begin(&s, "tinyasr:en-es-it-pt"))  // already here: never downloaded again
    }

    @Test func aHashMismatchFailsAndCanBeRetried() {
        var s = SpeechInstall()
        #expect(begin(&s, "tinyasr:en-ru-uk"))
        s.install(line: "progress 0.4")
        s.install(line: "error The downloaded file encoder.int4.onnx is not the expected one. Try again.")
        #expect(ended(&s) == nil)
        #expect(s.state("tinyasr:en-ru-uk") == .failed("The downloaded file encoder.int4.onnx is not the expected one. Try again."))
        #expect(begin(&s, "tinyasr:en-ru-uk"))  // Try again
    }

    @Test func aDownloadThatStopsEarlyIsAFailure() {
        var s = SpeechInstall()
        #expect(begin(&s, "tinyasr:en-ru-uk"))
        s.install(line: "progress 0.1")
        #expect(ended(&s) == nil)  // the tool exited without "ready"
        #expect(s.state("tinyasr:en-ru-uk") == .failed("The download stopped. Try again."))
    }

    @Test func cancelLeavesTheModelMissing() {
        var s = SpeechInstall()
        #expect(begin(&s, "tinyasr:fr-de"))
        s.install(line: "progress 0.3")
        s.cancel()
        #expect(s.working == nil)
        #expect(s.state("tinyasr:fr-de") == .missing)
        #expect(ended(&s) == nil)  // a late end after cancel changes nothing
        #expect(s.state("tinyasr:fr-de") == .missing)
        s.install(line: "ready")  // nor a late line
        #expect(s.state("tinyasr:fr-de") == .missing)
    }

    @Test func unknownModelsAndLinesAreIgnored() {
        var s = SpeechInstall()
        #expect(!begin(&s, "whisper:huge"))
        s.status(line: "whisper:huge ready")
        s.status(line: "garbage")
        #expect(s.states.isEmpty)
    }

    @Test func theDefaultIsTheBrainsDefault() {
        #expect(LocalSpeechModel.named(LocalSpeechModel.defaultID)?.isDefault == true)
        #expect(LocalSpeechModel.all.filter(\.isDefault).count == 1)
    }
}
