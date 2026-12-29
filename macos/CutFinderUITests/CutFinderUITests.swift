import XCTest

/// End-to-end UI tests. Each test launches the Debug app against a throwaway home
/// (`CUTFINDER_HOME` + `HOME`), so it starts with no library bound and never touches the
/// real `~/.cutfinder`, library, or an installed CutFinder that may be running.
/// The engine is the repo's `backend/.venv` (run `make setup` first).
final class CutFinderUITests: XCTestCase {
    nonisolated(unsafe) private var home: URL!

    override func setUpWithError() throws {
        continueAfterFailure = false
        home = FileManager.default.temporaryDirectory.appendingPathComponent("cutfinder-uitest-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: home.appendingPathComponent("Library/Application Support/CutFinder"),
                                                withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: home)
    }

    @MainActor
    private func launch(language: String) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchEnvironment["CUTFINDER_HOME"] = home.path
        app.launchEnvironment["HOME"] = home.path
        app.launchArguments += ["-AppleLanguages", "(\(language))"]
        app.launch()
        return app
    }

    /// The engine has to boot before the onboarding screen shows.
    @MainActor
    private func waitForText(_ app: XCUIApplication, _ text: String, timeout: TimeInterval = 90) {
        XCTAssertTrue(app.staticTexts[text].waitForExistence(timeout: timeout), "“\(text)” never appeared")
    }

    @MainActor
    func testOnboardingInChinese() {
        let app = launch(language: "zh-Hans")
        waitForText(app, "选择素材库")
        XCTAssertTrue(app.buttons["选择文件夹…"].exists)
    }

    @MainActor
    func testOnboardingInEnglish() {
        let app = launch(language: "en")
        waitForText(app, "Choose a library")
        XCTAssertTrue(app.buttons["Choose folder…"].exists)
        XCTAssertFalse(app.staticTexts["选择素材库"].exists)
    }

    @MainActor
    func testTabNavigationByKeyboard() {
        let app = launch(language: "en")
        waitForText(app, "Choose a library")

        app.typeKey("2", modifierFlags: .command)
        waitForText(app, "Task queue", timeout: 5)
        waitForText(app, "No tasks yet", timeout: 10)

        app.typeKey("3", modifierFlags: .command)
        waitForText(app, "Cut Assistance", timeout: 5)

        app.typeKey("7", modifierFlags: .command)
        waitForText(app, "Effects library", timeout: 5)

        app.typeKey("8", modifierFlags: .command)
        waitForText(app, "Sound library", timeout: 5)

        app.typeKey("1", modifierFlags: .command)
        waitForText(app, "Choose a library", timeout: 5)
    }
}
