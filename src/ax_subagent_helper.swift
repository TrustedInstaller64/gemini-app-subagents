import ApplicationServices
import Cocoa
import CryptoKit
import Darwin
import Foundation

// MARK: - Constants & JSON Output

let kHelperVersion = "1.3.1"
let kGeminiBundleID = "com.google.GeminiMacOS"

struct HelperOutput: Codable {
    var ok: Bool
    var code: Int
    var version: String?
    var message: String?
    var error: String?
    var app_installed: Bool?
    var app_path: String?
    var app_running: Bool?
    var app_auto_launched: Bool?
    var ax_trusted: Bool?
    var window_count: Int?
    var worker_window_title: String?
    var current_model: String?
    var model_actual: String?
    var model_changed: Bool?
    var model_matched: Bool?
    var available_models: [String]?
    var menu_capabilities: [String: Bool]?
    var canvas_identifiers_ready: Bool?
    var response: String?
    var research_plan: String?
    var ready_to_start: Bool?
    var canvas_content: String?
    var canvas_mode: String?
    var rate_limited: Bool?
    var quota_exhausted: Bool?
    var conv_id: String?
    var conv_ids: [String]?
    var conv_found: Bool?
    var in_progress: Bool?
    var needs_attention: Bool?
    var confirmation_title: String?
    var confirmation_body: String?
    var confirmation_sha256: String?
    var confirmation_truncated: Bool?
    var card_category: String?
    var approved_tool: String?
    var denied_tool: String?
    var last_assistant_text: String?
    var body_text: String?
    var backup_skipped: Bool?
    var maybe_sent: Bool?
    var session_mode: String?
    var chat_deleted: Bool?
    var bound_folder: String?
    var folder_bind_failed: Bool?
}

func sha256Hex(_ text: String) -> String {
    let digest = SHA256.hash(data: Data(text.utf8))
    return digest.map { String(format: "%02x", $0) }.joined()
}

/// 跨进程 UI 派发临界区互斥锁（展开 ~、自动建私有状态目录；仅锁住 UI 操作临界区）。
func acquireUiDispatchLock() -> Int32 {
    let rawDir: String
    if let envDir = ProcessInfo.processInfo.environment["GEMINI_SUBAGENT_STATE_DIR"]?.trimmingCharacters(in: .whitespacesAndNewlines),
       !envDir.isEmpty {
        rawDir = envDir
    } else {
        rawDir = "~/.cache/gemini-app-subagents"
    }
    let dirPath = (rawDir as NSString).expandingTildeInPath
    try? FileManager.default.createDirectory(atPath: dirPath, withIntermediateDirectories: true, attributes: nil)
    let lockPath = (dirPath as NSString).appendingPathComponent("ax_ui.lock")
    let fd = open(lockPath, O_CREAT | O_RDWR, 0o600)
    if fd >= 0 {
        _ = flock(fd, LOCK_EX)
    } else if let msg = "[warn] 无法打开 UI 互斥锁文件 \(lockPath) (errno=\(errno))\n".data(using: .utf8) {
        FileHandle.standardError.write(msg)
    }
    return fd
}

func releaseUiDispatchLock(_ fd: Int32) {
    guard fd >= 0 else { return }
    _ = flock(fd, LOCK_UN)
    _ = close(fd)
}

func emitAndExit(_ out: HelperOutput) -> Never {
    let enc = JSONEncoder()
    enc.outputFormatting = [.sortedKeys]
    if let data = try? enc.encode(out), let str = String(data: data, encoding: .utf8) {
        print(str)
    } else {
        print("{\"ok\":false,\"code\":1,\"error\":\"JSON编码失败\"}")
    }
    exit(Int32(out.code))
}

// MARK: - Safe CoreFoundation / AXUIElement Helpers

func asAXUIElement(_ ref: CFTypeRef?) -> AXUIElement? {
    guard let r = ref, CFGetTypeID(r) == AXUIElementGetTypeID() else { return nil }
    return unsafeBitCast(r, to: AXUIElement.self)
}

func axAttr(_ el: AXUIElement, _ attr: String) -> CFTypeRef? {
    var val: CFTypeRef?
    let err = AXUIElementCopyAttributeValue(el, attr as CFString, &val)
    return err == .success ? val : nil
}

func axString(_ el: AXUIElement, _ attr: String) -> String {
    guard let val = axAttr(el, attr) else { return "" }
    if let s = val as? String { return s }
    if let n = val as? NSNumber { return n.stringValue }
    return ""
}

func axBool(_ el: AXUIElement, _ attr: String) -> Bool? {
    guard let val = axAttr(el, attr) else { return nil }
    if let b = val as? Bool { return b }
    if let n = val as? NSNumber { return n.boolValue }
    return nil
}

func axChildren(_ el: AXUIElement) -> [AXUIElement] {
    guard let arr = axAttr(el, kAXChildrenAttribute) as? [AXUIElement] else { return [] }
    return arr
}

func axParent(_ el: AXUIElement) -> AXUIElement? {
    return asAXUIElement(axAttr(el, kAXParentAttribute))
}

func axActionNames(_ el: AXUIElement) -> [String] {
    var namesRef: CFArray?
    let err = AXUIElementCopyActionNames(el, &namesRef)
    guard err == .success, let arr = namesRef as? [String] else { return [] }
    return arr
}

func supportsAXPress(_ el: AXUIElement) -> Bool {
    return axActionNames(el).contains(kAXPressAction)
}

func hasChildButton(_ el: AXUIElement, maxDepth: Int = 4) -> Bool {
    for c in axChildren(el) {
        if axFind(c, maxDepth: maxDepth, pred: { child in
            let r = axString(child, kAXRoleAttribute)
            return r == "AXButton" || r == "AXLink"
        }) != nil {
            return true
        }
    }
    return false
}

func cleanAxText(_ raw: String) -> String {
    return raw
        .replacingOccurrences(of: "\u{FFFC}", with: "")
        .trimmingCharacters(in: .whitespacesAndNewlines)
}

@discardableResult
func axPress(_ el: AXUIElement) -> AXError {
    return AXUIElementPerformAction(el, kAXPressAction as CFString)
}

@discardableResult
func axCancel(_ el: AXUIElement) -> AXError {
    return AXUIElementPerformAction(el, kAXCancelAction as CFString)
}

func axFind(_ root: AXUIElement, maxDepth: Int = 18, depth: Int = 0, pred: (AXUIElement) -> Bool) -> AXUIElement? {
    if depth > maxDepth { return nil }
    if pred(root) { return root }
    for c in axChildren(root) {
        if let found = axFind(c, maxDepth: maxDepth, depth: depth + 1, pred: pred) {
            return found
        }
    }
    return nil
}

func axFindAll(_ root: AXUIElement, maxDepth: Int = 18, depth: Int = 0, pred: (AXUIElement) -> Bool, out: inout [AXUIElement]) {
    if depth > maxDepth { return }
    if pred(root) { out.append(root) }
    for c in axChildren(root) {
        axFindAll(c, maxDepth: maxDepth, depth: depth + 1, pred: pred, out: &out)
    }
}

func waitUntil(timeoutSec: Double, intervalMs: UInt32 = 80, cond: () -> Bool) -> Bool {
    let deadline = CFAbsoluteTimeGetCurrent() + timeoutSec
    while CFAbsoluteTimeGetCurrent() < deadline {
        if cond() { return true }
        usleep(intervalMs * 1000)
    }
    return cond()
}

// MARK: - Gemini App Discovery, Silent Background Launch & Parent Window Protection

func getGeminiApp() -> NSRunningApplication? {
    return NSRunningApplication.runningApplications(withBundleIdentifier: kGeminiBundleID).first
}

/// 若 Gemini.app 未运行且允许自动拉起，使用 open -g -j 后台无焦点静默启动并等待菜单栏就绪。
func ensureGeminiRunning(autoLaunch: Bool, timeoutSec: Double = 12.0) -> (app: NSRunningApplication?, launched: Bool, error: String?) {
    if let existing = getGeminiApp() {
        return (existing, false, nil)
    }
    guard autoLaunch else {
        return (nil, false, "Gemini.app 当前未运行，请先打开并登录 Gemini.app")
    }
    guard NSWorkspace.shared.urlForApplication(withBundleIdentifier: kGeminiBundleID) != nil else {
        return (nil, false, "未在本机检测到正版 Gemini.app（\(kGeminiBundleID)）")
    }
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
    proc.arguments = ["-g", "-j", "-b", kGeminiBundleID]
    proc.standardOutput = FileHandle.nullDevice
    proc.standardError = FileHandle.nullDevice
    do {
        try proc.run()
        proc.waitUntilExit()
    } catch {
        return (nil, false, "后台静默启动 Gemini.app 失败: \(error.localizedDescription)")
    }

    var foundApp: NSRunningApplication? = nil
    let ready = waitUntil(timeoutSec: timeoutSec, intervalMs: 250) {
        guard let candidate = getGeminiApp() else { return false }
        let axApp = AXUIElementCreateApplication(candidate.processIdentifier)
        if axAttr(axApp, kAXMenuBarAttribute) != nil {
            foundApp = candidate
            return true
        }
        return false
    }
    if ready, let app = foundApp ?? getGeminiApp() {
        return (app, true, nil)
    }
    return (nil, true, "已尝试后台静默启动 Gemini.app，但等待无障碍菜单就绪超时")
}

func getStandardWindows(_ axApp: AXUIElement) -> [AXUIElement] {
    var result: [AXUIElement] = []
    func appendIfStandard(_ candidate: AXUIElement) {
        let role = axString(candidate, kAXRoleAttribute)
        let sub = axString(candidate, kAXSubroleAttribute)
        guard role == "AXWindow" && sub == "AXStandardWindow" else { return }
        if !result.contains(where: { CFEqual($0, candidate) }) {
            result.append(candidate)
        }
    }
    // 严格仅返回标准应用窗口 AXStandardWindow，彻底排除 Mini Chat (AXDialog)
    if let wins = axAttr(axApp, kAXWindowsAttribute) as? [AXUIElement] {
        for w in wins {
            appendIfStandard(w)
        }
    }
    // 跨 macOS Space / 全屏桌面补充合并 MainWindow 与 FocusedWindow（CFEqual 去重）
    for attr in [kAXMainWindowAttribute, kAXFocusedWindowAttribute] {
        if let extra = asAXUIElement(axAttr(axApp, attr)) {
            appendIfStandard(extra)
        }
    }
    return result
}

func getMainWindow(_ axApp: AXUIElement) -> AXUIElement? {
    if let mw = asAXUIElement(axAttr(axApp, kAXMainWindowAttribute)),
       axString(mw, kAXSubroleAttribute) == "AXStandardWindow" {
        return mw
    }
    return getStandardWindows(axApp).first
}

/// 静默将目标后台标准窗口设为 Gemini.app 内部 MainWindow（绝不激活应用到屏幕前台），确保菜单栏动作精准指向目标窗。
func setAppMainWindowQuietly(_ win: AXUIElement) {
    _ = AXUIElementSetAttributeValue(win, kAXMainAttribute as CFString, kCFBooleanTrue)
    usleep(100_000)
}

func findMenuItem(_ axApp: AXUIElement, titles: [String]) -> AXUIElement? {
    guard let mb = asAXUIElement(axAttr(axApp, kAXMenuBarAttribute)) else { return nil }
    let targetSet = Set(titles.map { $0.lowercased() })
    return axFind(mb, maxDepth: 8) { el in
        let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return targetSet.contains(t)
    }
}

func hasSidebarCapability(_ win: AXUIElement) -> Bool {
    if findSidebarContainer(win) != nil { return true }
    return axFind(win, maxDepth: 10, pred: { axString($0, "AXIdentifier") == "sidebar_toggle" }) != nil
}

/// 全程复用 Gemini.app 唯一主窗口（100% 永不调用“新窗口 / New Window”，避免弹窗抢占桌面）。
func ensurePrimaryMainWindow(_ axApp: AXUIElement) -> (window: AXUIElement?, created: Bool, error: String?) {
    let prevFrontApp = NSWorkspace.shared.frontmostApplication
    func restoreFrontmostIfStolen() {
        if let prev = prevFrontApp,
           prev.bundleIdentifier != kGeminiBundleID,
           NSWorkspace.shared.frontmostApplication?.bundleIdentifier == kGeminiBundleID {
            _ = prev.activate(options: [])
        }
    }

    let wins = getStandardWindows(axApp)
    let mainWin = getMainWindow(axApp)
    let sidebarWins = wins.filter { hasSidebarCapability($0) }
    if !sidebarWins.isEmpty {
        if let mw = mainWin, sidebarWins.contains(where: { CFEqual($0, mw) }) {
            return (mw, false, nil)
        }
        return (sidebarWins.first, false, nil)
    }

    if let existing = mainWin ?? wins.first {
        return (existing, false, nil)
    }

    if let openItem = findMenuItem(axApp, titles: ["打开应用", "Open App", "Open Gemini"]) {
        _ = axPress(openItem)
        let appeared = waitUntil(timeoutSec: 4.5, intervalMs: 100) {
            !getStandardWindows(axApp).isEmpty
        }
        restoreFrontmostIfStolen()
        if appeared {
            let afterWins = getStandardWindows(axApp)
            let picked = afterWins.first(where: { hasSidebarCapability($0) }) ?? afterWins.first
            return (picked, false, nil)
        }
    }

    return (nil, false, "未能定位或唤出 Gemini.app 后台主窗口（AXStandardWindow）")
}

func ensureDedicatedWorkerWindow(_ axApp: AXUIElement, forceNewWindow: Bool = false) -> (window: AXUIElement?, created: Bool, error: String?) {
    _ = forceNewWindow
    return ensurePrimaryMainWindow(axApp)
}

func ensureSidebarWindow(_ axApp: AXUIElement) -> (window: AXUIElement?, error: String?) {
    let res = ensurePrimaryMainWindow(axApp)
    return (res.window, res.error)
}

func closeWorkerWindowSafely(_ axApp: AXUIElement, _ window: AXUIElement) {
    // 绝不关闭用户主窗口（带侧边栏的完整主窗或唯一标准窗）
    if hasSidebarCapability(window) { return }
    let wins = getStandardWindows(axApp)
    guard wins.count > 1 else { return }
    if let closeBtn = asAXUIElement(axAttr(window, kAXCloseButtonAttribute)) {
        _ = axPress(closeBtn)
    }
}

func pressWindowNewChatButton(_ axApp: AXUIElement, _ win: AXUIElement) {
    if let btn = axFind(win, maxDepth: 12, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let d = axString(el, kAXDescriptionAttribute)
        let t = axString(el, kAXTitleAttribute)
        return d == "发起新对话" || d.lowercased() == "new chat" || t == "发起新对话" || t.lowercased() == "new chat"
    }) {
        _ = axPress(btn)
        usleep(350_000)
        return
    }
    setAppMainWindowQuietly(win)
    if let newChat = findMenuItem(axApp, titles: ["发起新对话", "New Chat", "New chat"]) {
        _ = axPress(newChat)
        usleep(450_000)
    }
}

func isTemporaryChatComposer(_ w: AXUIElement) -> Bool {
    if let ta = findComposerTextArea(w) {
        let d = axString(ta, kAXDescriptionAttribute).lowercased()
        if d.contains("临时对话") || d.contains("temporary") {
            return true
        }
    }
    return false
}

func findTempChatToggleButton(_ w: AXUIElement) -> AXUIElement? {
    return axFind(w, maxDepth: 15) { el in
        if axString(el, "AXIdentifier") == "tempChat_button" { return true }
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let d = axString(el, kAXDescriptionAttribute).lowercased()
        let t = axString(el, kAXTitleAttribute).lowercased()
        return d.contains("临时对话") || t.contains("临时对话") || d.contains("temporary chat") || t.contains("temporary chat")
    }
}

/// 在主窗口后台开启全新空白普通对话（确保退出任何残留临时对话开关，回到普通对话模式）。
@discardableResult
func activateFreshStandardChat(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    pressWindowNewChatButton(axApp, win)
    if let askBtn = axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-ask" }) {
        _ = axPress(askBtn)
        usleep(250_000)
    } else {
        setAppMainWindowQuietly(win)
        if let swChat = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) {
            _ = axPress(swChat)
            usleep(250_000)
        }
    }
    if isTemporaryChatComposer(win) {
        if let tempBtn = findTempChatToggleButton(win) {
            _ = axPress(tempBtn)
            _ = waitUntil(timeoutSec: 2.0, intervalMs: 80) { !isTemporaryChatComposer(win) }
        }
    }
    return !isTemporaryChatComposer(win)
}

/// 在主窗口后台精准开启全新空白临时对话（先回到空白新对话对话态，再直点窗口内 tempChat_button）。
@discardableResult
func activateFreshTemporaryChat(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    // 若当前不在空白临时对话（例如停留在历史对话、任务槽位或非空临时对话），先回到新对话并切回对话模式
    if !isTemporaryChatComposer(win) || countCopyButtons(win) > 0 {
        pressWindowNewChatButton(axApp, win)
        if let askBtn = axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-ask" }) {
            _ = axPress(askBtn)
            usleep(250_000)
        }
    }

    if !isTemporaryChatComposer(win) {
        _ = waitUntil(timeoutSec: 1.5, intervalMs: 80) { findTempChatToggleButton(win) != nil }
        if let tempBtn = findTempChatToggleButton(win) {
            _ = axPress(tempBtn)
            if waitUntil(timeoutSec: 2.5, intervalMs: 80, cond: { isTemporaryChatComposer(win) }) {
                return true
            }
        }
        setAppMainWindowQuietly(win)
        if let tempItem = findMenuItem(axApp, titles: ["发起新的临时对话", "New Temporary Chat"]) {
            _ = axPress(tempItem)
            if waitUntil(timeoutSec: 2.5, intervalMs: 80, cond: { isTemporaryChatComposer(win) }) {
                return true
            }
        }
    }
    return isTemporaryChatComposer(win)
}

/// 任务模式 UI 指纹强校验：满足其一且非临时对话。
func isTaskModeComposer(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    if isTemporaryChatComposer(win) {
        return false
    }
    if let assignBtn = axFind(win, maxDepth: 16, pred: { el in
        axString(el, kAXRoleAttribute) == "AXButton" && axString(el, "AXIdentifier") == "chat-input-mode-assign"
    }) {
        if axBool(assignBtn, kAXSelectedAttribute) == true {
            return true
        }
        let helpLow = axString(assignBtn, kAXHelpAttribute).lowercased()
        if helpLow.contains("切换到对话") || helpLow.contains("switch to chat") {
            return true
        }
    }
    if let ta = findComposerTextArea(win) {
        let desc = axString(ta, kAXDescriptionAttribute)
        if desc.contains("分配任务") || desc.lowercased().contains("assign") {
            return true
        }
    }
    let hasSwitchToChat = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) != nil
    let switchToTaskItem = findMenuItem(axApp, titles: ["切换到任务", "Switch to Task"])
    let hasEnabledSwitchToTask = switchToTaskItem.map { axBool($0, kAXEnabledAttribute) != false } ?? false
    if hasSwitchToChat && !hasEnabledSwitchToTask {
        return true
    }
    return false
}

/// 强制切换到任务模式并校验任务模式 UI 指纹生效。
@discardableResult
func ensureTaskModeActive(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    if isTaskModeComposer(axApp, win) {
        return true
    }
    if let taskBtn = axFind(win, maxDepth: 16, pred: { axString($0, "AXIdentifier") == "chat-input-mode-assign" }) {
        _ = axPress(taskBtn)
        if waitUntil(timeoutSec: 2.0, intervalMs: 80, cond: { isTaskModeComposer(axApp, win) }) {
            return true
        }
    }
    setAppMainWindowQuietly(win)
    if let swTask = findMenuItem(axApp, titles: ["切换到任务", "Switch to Task"]) {
        _ = axPress(swTask)
    }
    return waitUntil(timeoutSec: 3.0, intervalMs: 80) {
        isTaskModeComposer(axApp, win)
    }
}

func canonicalizePath(_ rawPath: String) -> String {
    let trimmed = rawPath.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return "" }
    let expanded = (trimmed as NSString).expandingTildeInPath
    var resolved = (expanded as NSString).resolvingSymlinksInPath
    while resolved.count > 1 && resolved.hasSuffix("/") {
        resolved.removeLast()
    }
    return resolved
}

func findTaskFolderButton(_ win: AXUIElement) -> AXUIElement? {
    let contentRoot = findContentContainer(win)
    // 1. 优先匹配未绑定态的“文件夹”按钮
    if let exact = axFind(contentRoot, maxDepth: 18, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let h = axString(el, kAXHelpAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return d == "文件夹" || h == "文件夹" || t == "文件夹" ||
            d == "folder" || h == "folder" || t == "folder" ||
            d == "folders" || h == "folders" || t == "folders"
    }) {
        return exact
    }

    // 2. 历史已绑定目录槽位：在输入栏工具条容器（附加/Attach 与 共享屏幕/tab_stop_model_selector 之间）定位文件夹按钮
    var searchRoot: AXUIElement = contentRoot
    if let ta = findComposerTextArea(win) {
        var cur: AXUIElement? = ta
        for _ in 0..<6 {
            guard let p = cur.flatMap({ axParent($0) }) else { break }
            searchRoot = p
            let hasModelSel = axFind(p, maxDepth: 8, pred: { axString($0, "AXIdentifier") == "tab_stop_model_selector" }) != nil
            if hasModelSel { break }
            cur = p
        }
    }

    var btns: [AXUIElement] = []
    axFindAll(searchRoot, maxDepth: 12, pred: { el in
        axString(el, kAXRoleAttribute) == "AXButton"
    }, out: &btns)

    let excludedIds: Set<String> = [
        "tab_stop_model_selector",
        "mic_button",
        "stc_button",
        "send_button",
        "stop_button",
        "tempChat_button",
    ]
    let excludedKeywords = [
        "附加", "attach", "共享屏幕", "share screen", "选择模型", "choose model", "select model",
        "麦克风", "语音", "mic", "发送", "send", "停止", "stop", "侧边栏", "sidebar",
        "发起新对话", "new chat", "临时对话", "temporary", "复制", "copy", "切换", "switch",
    ]

    var attachIdx: Int? = nil
    var rightAnchorIdx: Int? = nil
    for (idx, b) in btns.enumerated() {
        let id = axString(b, "AXIdentifier")
        let combined = "\(axString(b, kAXDescriptionAttribute)) \(axString(b, kAXHelpAttribute)) \(axString(b, kAXTitleAttribute))".lowercased()
        if attachIdx == nil && (combined.contains("附加") || combined.contains("attach")) {
            attachIdx = idx
        }
        if rightAnchorIdx == nil && (id == "tab_stop_model_selector" || combined.contains("共享屏幕") || combined.contains("share screen")) {
            rightAnchorIdx = idx
        }
    }

    func isCandidateFolderBtn(_ b: AXUIElement) -> Bool {
        let id = axString(b, "AXIdentifier")
        if excludedIds.contains(id) || id.hasPrefix("chat-input-mode-") || id.hasPrefix("zero_state_") || id.hasPrefix("sidebar.") {
            return false
        }
        let d = axString(b, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let h = axString(b, kAXHelpAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let t = axString(b, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let combined = "\(d) \(h) \(t)".lowercased()
        if combined.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return false
        }
        for kw in excludedKeywords {
            if combined.contains(kw) {
                return false
            }
        }
        return true
    }

    if let lo = attachIdx, let hi = rightAnchorIdx, lo + 1 < hi {
        for idx in (lo + 1)..<hi {
            if isCandidateFolderBtn(btns[idx]) {
                return btns[idx]
            }
        }
    }
    return btns.first(where: isCandidateFolderBtn)
}

func extractFolderMenuItemPath(_ item: AXUIElement) -> String {
    let directVal = axString(item, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
    if directVal == "~" || directVal.hasPrefix("~/") || directVal.hasPrefix("/") {
        return directVal
    }
    var statics: [AXUIElement] = []
    axFindAll(item, maxDepth: 4, pred: { axString($0, kAXRoleAttribute) == "AXStaticText" }, out: &statics)
    for st in statics {
        let v = axString(st, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        if v == "~" || v.hasPrefix("~/") || v.hasPrefix("/") {
            return v
        }
    }
    for attr in [kAXTitleAttribute, kAXDescriptionAttribute] {
        let v = axString(item, attr).trimmingCharacters(in: .whitespacesAndNewlines)
        if v == "~" || v.hasPrefix("~/") || v.hasPrefix("/") {
            return v
        }
    }
    return ""
}

func findTaskFolderMenu(_ axApp: AXUIElement, _ win: AXUIElement) -> AXUIElement? {
    func isFolderMenu(_ el: AXUIElement) -> Bool {
        guard axString(el, kAXRoleAttribute) == "AXMenu" else { return false }
        if axFind(el, maxDepth: 6, pred: { axString($0, "AXIdentifier") == "performAction" }) != nil {
            return true
        }
        if axFind(el, maxDepth: 6, pred: { node in
            let d = axString(node, kAXDescriptionAttribute).lowercased()
            return d.contains("搜索文件夹") || d.contains("search folders")
        }) != nil {
            return true
        }
        var items: [AXUIElement] = []
        axFindAll(el, maxDepth: 6, pred: { axString($0, kAXRoleAttribute) == "AXMenuItem" }, out: &items)
        return items.contains { !extractFolderMenuItemPath($0).isEmpty }
    }

    if let m = axFind(win, maxDepth: 14, pred: isFolderMenu) {
        return m
    }
    for child in axChildren(axApp) {
        if axString(child, kAXRoleAttribute) == "AXMenuBar" { continue }
        if let m = axFind(child, maxDepth: 10, pred: isFolderMenu) {
            return m
        }
    }
    return nil
}

/// 在任务模式输入栏的关联文件夹弹窗中真实点选精确目录或最深已关联祖先目录；绝不点击“添加新文件夹…”。
func bindTaskFolderInComposer(
    _ axApp: AXUIElement,
    _ win: AXUIElement,
    mountDir: String
) -> (ok: Bool, boundPath: String?, error: String?) {
    let targetReal = canonicalizePath(mountDir)
    guard !targetReal.isEmpty else {
        return (false, nil, "目标挂载目录为空")
    }
    guard let folderBtn = findTaskFolderButton(win) else {
        return (false, nil, "未在任务模式输入栏找到文件夹选择按钮")
    }

    var menu: AXUIElement? = findTaskFolderMenu(axApp, win)
    if menu == nil {
        _ = axPress(folderBtn)
        _ = waitUntil(timeoutSec: 2.5, intervalMs: 60) {
            if let m = findTaskFolderMenu(axApp, win) {
                menu = m
                return true
            }
            return false
        }
    }
    if menu == nil {
        setAppMainWindowQuietly(win)
        _ = axPress(folderBtn)
        _ = waitUntil(timeoutSec: 2.0, intervalMs: 60) {
            if let m = findTaskFolderMenu(axApp, win) {
                menu = m
                return true
            }
            return false
        }
    }
    guard let activeMenu = menu else {
        return (false, nil, "点击任务模式文件夹按钮后未弹出关联文件夹菜单")
    }

    var items: [AXUIElement] = []
    axFindAll(activeMenu, maxDepth: 8, pred: { axString($0, kAXRoleAttribute) == "AXMenuItem" }, out: &items)

    var candidates: [(el: AXUIElement, realPath: String)] = []
    for item in items {
        let id = axString(item, "AXIdentifier")
        if id == "performAction" { continue }
        let titleLow = axString(item, kAXTitleAttribute).lowercased()
        let descLow = axString(item, kAXDescriptionAttribute).lowercased()
        if titleLow.contains("添加新文件夹") || titleLow.contains("add new folder") || titleLow.contains("add folder") ||
            descLow.contains("添加新文件夹") || descLow.contains("add new folder") {
            continue
        }
        let rawPath = extractFolderMenuItemPath(item)
        if rawPath.isEmpty { continue }
        let itemReal = canonicalizePath(rawPath)
        if itemReal.isEmpty || itemReal == "/" { continue }
        if itemReal == targetReal || targetReal.hasPrefix(itemReal + "/") {
            candidates.append((item, itemReal))
        }
    }

    candidates.sort { $0.realPath.count > $1.realPath.count }
    guard let best = candidates.first else {
        _ = axCancel(activeMenu)
        _ = waitUntil(timeoutSec: 1.0, intervalMs: 50) { findTaskFolderMenu(axApp, win) == nil }
        return (
            false,
            nil,
            "目标目录 \(targetReal) 未在 Gemini.app 任务模式中关联，请先在 Gemini.app 设置 → 任务 → 关联的文件夹中添加该目录或其父目录"
        )
    }

    _ = axPress(best.el)
    let closed = waitUntil(timeoutSec: 2.0, intervalMs: 60) {
        findTaskFolderMenu(axApp, win) == nil
    }
    if !closed, let remainingMenu = findTaskFolderMenu(axApp, win) {
        _ = axCancel(remainingMenu)
        usleep(120_000)
    }
    return (true, best.realPath, nil)
}

// MARK: - Composer, Sidebar, Mode & Model Selectors

func findComposerTextArea(_ win: AXUIElement) -> AXUIElement? {
    return axFind(win, maxDepth: 20) { el in
        guard axString(el, kAXRoleAttribute) == "AXTextArea" else { return false }
        let desc = axString(el, kAXDescriptionAttribute)
        let help = axString(el, kAXHelpAttribute)
        if desc.contains("源代码编辑器") || desc.lowercased().contains("source editor") {
            return false
        }
        return desc.contains("分配任务") || desc.contains("接下来做什么") || desc.contains("问问") ||
            desc.contains("你想研究什么") || desc.contains("Assign") || desc.contains("Ask") ||
            desc.lowercased().contains("what do you want to research") ||
            desc.lowercased().contains("what's next") || help.contains("Gemini") || !desc.isEmpty
    } ?? axFind(win, maxDepth: 20) { el in
        guard axString(el, kAXRoleAttribute) == "AXTextArea" else { return false }
        let desc = axString(el, kAXDescriptionAttribute)
        return !desc.contains("源代码编辑器") && !desc.lowercased().contains("source editor")
    }
}

func findSendButton(_ win: AXUIElement) -> AXUIElement? {
    return axFind(win, maxDepth: 18) { axString($0, "AXIdentifier") == "send_button" }
}

func findStopButton(_ win: AXUIElement) -> AXUIElement? {
    return axFind(win, maxDepth: 18) { axString($0, "AXIdentifier") == "stop_button" }
}

func findModelSelectorButton(_ win: AXUIElement) -> AXUIElement? {
    if let exact = axFind(win, maxDepth: 18, pred: { axString($0, "AXIdentifier") == "tab_stop_model_selector" }) {
        return exact
    }
    return axFind(win, maxDepth: 18) { el in
        let role = axString(el, kAXRoleAttribute)
        guard role == "AXButton" || role == "AXPopUpButton" || role == "AXMenuButton" else { return false }
        let desc = axString(el, kAXDescriptionAttribute).lowercased()
        let help = axString(el, kAXHelpAttribute).lowercased()
        return desc.contains("选择模型") || desc.contains("choose model") || desc.contains("select model") ||
            help.contains("下一个模型") || help.contains("next model")
    }
}

func parseModelName(_ btn: AXUIElement) -> String {
    let raw = [
        axString(btn, kAXDescriptionAttribute),
        axString(btn, kAXTitleAttribute),
        axString(btn, kAXValueAttribute),
    ].first { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty } ?? ""
    let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return "" }
    let suffixes = ["，选择模型", ", 选择模型", "，Choose model", ", Choose model", "，Select model", ", Select model", "选择模型", "Choose model", "Select model"]
    for s in suffixes {
        if let r = trimmed.range(of: s, options: [.caseInsensitive]) {
            let head = String(trimmed[..<r.lowerBound]).trimmingCharacters(in: CharacterSet(charactersIn: " ,，\t\n"))
            if !head.isEmpty { return head }
        }
    }
    return trimmed
}

func readModelName(_ win: AXUIElement) -> String {
    guard let btn = findModelSelectorButton(win) else { return "" }
    return parseModelName(btn)
}

struct ModelSpec: Equatable {
    var family: String
    var tier: String // "xhigh" | "high" | "medium" | "low" | "default"
}

func normalizeModelTokens(_ raw: String) -> [String] {
    var s = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let zhMap: [(String, String)] = [
        ("极高", " xhigh "),
        ("超高", " xhigh "),
        ("最高", " xhigh "),
        ("高", " high "),
        ("中", " medium "),
        ("低", " low "),
        ("标准", " low "),
        ("自动", " auto "),
        ("碳", " carbon "),
        ("氖", " neon "),
        ("氢", " hydrogen "),
        ("氦", " helium "),
    ]
    for (k, v) in zhMap {
        s = s.replacingOccurrences(of: k, with: v)
    }
    let sep = CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "-_/()[]（）·,:，"))
    return s.components(separatedBy: sep).filter { !$0.isEmpty }
}

func parseModelSpec(_ raw: String) -> ModelSpec {
    let tokens = normalizeModelTokens(raw)
    if tokens.isEmpty {
        return ModelSpec(family: "", tier: "default")
    }
    let knownFamilies: Set<String> = ["carbon", "neon", "hydrogen", "helium", "auto", "pro", "flash", "ultra"]
    var family = ""
    for tok in tokens {
        if knownFamilies.contains(tok) {
            family = tok
            break
        }
    }
    if family.isEmpty {
        family = tokens[0]
    }
    var tier = "default"
    for tok in tokens {
        if tok == "xhigh" || tok == "extra" {
            tier = "xhigh"
            break
        } else if tok == "high" {
            tier = "high"
            break
        } else if tok == "medium" || tok == "med" {
            tier = "medium"
            break
        } else if tok == "low" || tok == "standard" || tok == "base" {
            tier = "low"
            break
        }
    }
    return ModelSpec(family: family, tier: tier)
}

/// 精确模型族 + 思考档位匹配：
/// - 任务模式（isTaskMode=true）：服务端锁定 think=1，无高低后缀，family 一致即匹配；
/// - 对话模式（isTaskMode=false）：请求 high/medium/xhigh 必须精确等值；请求 default/low 仅匹配 default 或 low，
///   彻底杜绝 "Carbon 高" / "Neon 高" 被误判为匹配低/标准档 "Carbon" / "Neon"。
func modelMatchesTarget(_ actual: String, target: String, isTaskMode: Bool = false) -> Bool {
    let a = parseModelSpec(actual)
    let t = parseModelSpec(target)
    if a.family.isEmpty || t.family.isEmpty { return false }
    if a.family != t.family { return false }
    if isTaskMode || t.family == "auto" {
        return true
    }
    if t.tier == "high" || t.tier == "medium" || t.tier == "xhigh" {
        return a.tier == t.tier
    }
    return a.tier == "default" || a.tier == "low"
}

func selectModelFromCandidates(
    _ axApp: AXUIElement,
    _ win: AXUIElement,
    candidates: [String],
    isTaskMode: Bool = false
) -> (ok: Bool, actual: String, changed: Bool, startModel: String, seen: [String]) {
    let startModel = readModelName(win)
    if candidates.isEmpty {
        return (true, startModel, false, startModel, startModel.isEmpty ? [] : [startModel])
    }

    let effectiveCandidates: [String]
    if isTaskMode {
        var seenFamilies = Set<String>()
        var deduped: [String] = []
        for raw in candidates {
            let fam = parseModelSpec(raw).family
            if fam.isEmpty || fam == "auto" { continue }
            if seenFamilies.insert(fam).inserted {
                deduped.append(fam)
            }
        }
        if deduped.isEmpty {
            return (false, startModel, false, startModel, startModel.isEmpty ? [] : [startModel])
        }
        effectiveCandidates = deduped
    } else {
        effectiveCandidates = candidates
    }

    // 仅当当前模型命中首选目标（effectiveCandidates.first）时直接短路；严禁提前命中 fallback 破坏五档路由
    if let primary = effectiveCandidates.first, modelMatchesTarget(startModel, target: primary, isTaskMode: isTaskMode) {
        return (true, startModel, false, startModel, [startModel])
    }
    guard let nextItem = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) else {
        return (false, startModel, false, startModel, startModel.isEmpty ? [] : [startModel])
    }
    setAppMainWindowQuietly(win)

    var seen: [String] = startModel.isEmpty ? [] : [startModel]
    var cur = startModel
    var failedSpecs: [ModelSpec] = []

    for cand in effectiveCandidates {
        let candSpec = parseModelSpec(cand)
        if failedSpecs.contains(candSpec) {
            continue
        }
        if modelMatchesTarget(cur, target: cand, isTaskMode: isTaskMode) {
            return (true, cur, cur != startModel, startModel, seen)
        }
        let loopStart = cur
        var completedFullCycle = false
        for _ in 0..<16 {
            _ = axPress(nextItem)
            let prev = cur
            _ = waitUntil(timeoutSec: 1.2, intervalMs: 50) {
                let now = readModelName(win)
                if !now.isEmpty && now != prev {
                    cur = now
                    return true
                }
                return false
            }
            if !cur.isEmpty && !seen.contains(cur) { seen.append(cur) }
            if modelMatchesTarget(cur, target: cand, isTaskMode: isTaskMode) {
                return (true, cur, cur != startModel, startModel, seen)
            }
            if cur == loopStart {
                completedFullCycle = true
                break
            }
        }
        if completedFullCycle {
            failedSpecs.append(candSpec)
        }
    }
    return (false, cur, cur != startModel, startModel, seen)
}

func restoreModelIfChanged(_ axApp: AXUIElement, _ win: AXUIElement, originalModel: String) {
    guard !originalModel.isEmpty else { return }
    let cur = readModelName(win)
    if cur == originalModel { return }
    guard let nextItem = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) else { return }
    setAppMainWindowQuietly(win)
    var now = cur
    for _ in 0..<16 {
        _ = axPress(nextItem)
        let prev = now
        _ = waitUntil(timeoutSec: 1.0, intervalMs: 50) {
            let m = readModelName(win)
            if !m.isEmpty && m != prev {
                now = m
                return true
            }
            return false
        }
        if now == originalModel { break }
    }
}

func findSplitPanes(_ win: AXUIElement) -> [AXUIElement] {
    guard let split = axFind(win, maxDepth: 4, pred: { axString($0, kAXRoleAttribute) == "AXSplitGroup" }) else {
        return []
    }
    return axChildren(split).filter { axString($0, kAXRoleAttribute) != "AXSplitter" }
}

func findSidebarContainer(_ win: AXUIElement) -> AXUIElement? {
    let panes = findSplitPanes(win)
    if panes.count >= 2 { return panes[0] }
    return nil
}

func findContentContainer(_ win: AXUIElement) -> AXUIElement {
    let panes = findSplitPanes(win)
    if panes.count >= 2, let last = panes.last { return last }
    return panes.first ?? win
}

func collectNonSidebarPanes(_ win: AXUIElement) -> [AXUIElement] {
    let panes = findSplitPanes(win)
    if panes.count >= 2 {
        return Array(panes.dropFirst())
    }
    return [findContentContainer(win)]
}

func collectNonSidebarContentTexts(_ win: AXUIElement, maxDepth: Int = 28) -> [String] {
    var texts: [String] = []
    for pane in collectNonSidebarPanes(win) {
        collectContentTexts(pane, maxDepth: maxDepth, out: &texts)
    }
    return texts
}

func hasCanvasEntryChip(_ win: AXUIElement) -> Bool {
    for pane in collectNonSidebarPanes(win) {
        let found = axFind(pane, maxDepth: 28) { el in
            let id = axString(el, "AXIdentifier")
            return id == "canvas-entry-chip" || id == "canvas-open-button" || id == "canvas-panel-title"
        }
        if found != nil { return true }
    }
    return false
}

func isUiChromeNoise(_ raw: String, winTitle: String = "") -> Bool {
    let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if t.isEmpty { return true }
    let strippedObj = t.replacingOccurrences(of: "\u{FFFC}", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
    if strippedObj.isEmpty { return true }
    let low = t.lowercased()
    let fixedNoise: Set<String> = [
        "发起新对话",
        "new chat",
        "临时对话",
        "temporary chat",
        "有可用更新",
        "update available",
        "gemini 是一款 ai 工具，其回答未必正确无误。",
        "gemini is an ai tool and its responses may not always be accurate.",
        "gemini may display inaccurate info",
    ]
    if fixedNoise.contains(low) { return true }
    if t.contains("临时对话不会显示在") || low.contains("temporary chats won't appear") ||
        t.contains("回答未必正确无误") || low.contains("responses may not always be accurate") {
        return true
    }
    let wt = winTitle.trimmingCharacters(in: .whitespacesAndNewlines)
    if !wt.isEmpty {
        if t == wt { return true }
        let prefixes = ["Gemini - ", "Gemini — ", "Gemini – "]
        for p in prefixes where wt.hasPrefix(p) {
            let bare = String(wt.dropFirst(p.count)).trimmingCharacters(in: .whitespacesAndNewlines)
            if !bare.isEmpty && t == bare { return true }
        }
    }
    return false
}

func countCopyButtons(_ win: AXUIElement) -> Int {
    var btns: [AXUIElement] = []
    axFindAll(findContentContainer(win), maxDepth: 22, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
        let id = axString(el, "AXIdentifier")
        return id == "copy-button" || id == "thumb-up-unselected" || id == "thumb-up-selected"
    }, out: &btns)
    // 每个已完成的回答同时渲染 copy-button 与 thumb-up；以 copy-button 为主、无 copy-button 时退回 thumb-up 计数
    let copyCount = btns.filter { axString($0, "AXIdentifier") == "copy-button" }.count
    return copyCount > 0 ? copyCount : btns.count
}

func collectContentTexts(
    _ el: AXUIElement,
    maxDepth: Int = 22,
    depth: Int = 0,
    skipEl: AXUIElement? = nil,
    includeHeadings: Bool = false,
    out: inout [String]
) {
    if depth > maxDepth { return }
    if let skip = skipEl, CFEqual(el, skip) { return }
    let role = axString(el, kAXRoleAttribute)
    if role == "AXOutline" || role == "AXTextArea" { return }
    if role == "AXStaticText" || (includeHeadings && role == "AXHeading") {
        let v = axString(el, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        let picked = !v.isEmpty ? v : (!d.isEmpty ? d : t)
        if !picked.isEmpty { out.append(picked) }
    }
    for c in axChildren(el) {
        collectContentTexts(c, maxDepth: maxDepth, depth: depth + 1, skipEl: skipEl, includeHeadings: includeHeadings, out: &out)
    }
}

/// 按文档树顺序提取右侧内容区最后一轮用户提问 (AXHeading) 之后的全部完整助手段落文本，并标注是否检测到提问头。
func extractLatestAssistantTurn(_ win: AXUIElement) -> (text: String?, sawHeading: Bool) {
    let root = findContentContainer(win)
    let winTitle = axString(win, kAXTitleAttribute)
    var currentTurn: [String] = []
    var sawHeading = false

    func walk(_ el: AXUIElement, _ depth: Int) {
        if depth > 24 { return }
        let role = axString(el, kAXRoleAttribute)
        if role == "AXOutline" || role == "AXTextArea" { return }
        if role == "AXHeading" {
            let v = axString(el, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let headingTxt = !v.isEmpty ? v : d
            if !headingTxt.isEmpty && !isUiChromeNoise(headingTxt, winTitle: winTitle) {
                sawHeading = true
                currentTurn.removeAll()
            }
        } else if role == "AXStaticText" {
            let v = axString(el, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let picked = !v.isEmpty ? v : (!d.isEmpty ? d : t)
            if !picked.isEmpty && !isUiChromeNoise(picked, winTitle: winTitle) {
                currentTurn.append(picked)
            }
        }
        for c in axChildren(el) {
            walk(c, depth + 1)
        }
    }
    walk(root, 0)
    guard sawHeading || !currentTurn.isEmpty else { return (nil, false) }
    let joined = currentTurn.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
    return (joined.isEmpty ? nil : joined, sawHeading)
}

func extractLatestAssistantTurnText(_ win: AXUIElement) -> String? {
    return extractLatestAssistantTurn(win).text
}

func detectRateLimitOrQuota(_ text: String) -> (rateLimited: Bool, quotaExhausted: Bool) {
    let low = text.lowercased()
    let rl = low.contains("too many requests") || text.contains("短时间内请求次数过多")
    let qe = low.contains("reached your usage limit") || low.contains("reached your current usage limit") ||
        text.contains("已达到用量限额") || text.contains("已达到当前用量限额")
    return (rl, qe)
}

/// 仅对独立短小报错横幅节点检测限流/限额，避免用户 Prompt 或长篇技术回复讨论限额概念触发误杀。
func detectRateLimitOrQuotaFromNodes(_ nodes: [String]) -> (rateLimited: Bool, quotaExhausted: Bool) {
    let nonEmpty = nodes.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    guard !nonEmpty.isEmpty, nonEmpty.count <= 4 else { return (false, false) }
    var rl = false
    var qe = false
    for node in nonEmpty where node.count <= 240 {
        let f = detectRateLimitOrQuota(node)
        if f.rateLimited { rl = true }
        if f.quotaExhausted { qe = true }
    }
    return (rl, qe)
}

/// 检测 Gemini.app 内容区是否弹出服务端回合错误卡片 (id="chat.failedTurnErrorView")，并可按需点击“返回”清理死锁卡片。
func inspectFailedTurnError(_ win: AXUIElement, dismissIfPresent: Bool = false) -> (present: Bool, message: String?, dismissed: Bool) {
    var errNodes: [AXUIElement] = []
    for pane in collectNonSidebarPanes(win) {
        axFindAll(pane, maxDepth: 24, pred: { axString($0, "AXIdentifier") == "chat.failedTurnErrorView" }, out: &errNodes)
    }
    guard !errNodes.isEmpty else {
        return (false, nil, false)
    }

    var rawTexts: [String] = []
    var backBtn: AXUIElement? = nil
    for node in errNodes {
        let role = axString(node, kAXRoleAttribute)
        if role == "AXStaticText" {
            let v = axString(node, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(node, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let t = axString(node, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let picked = !v.isEmpty ? v : (!d.isEmpty ? d : t)
            if !picked.isEmpty && picked.lowercased() != "warning" && !rawTexts.contains(picked) {
                rawTexts.append(picked)
            }
        } else if role == "AXButton" && backBtn == nil {
            let d = axString(node, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let t = axString(node, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let dl = d.lowercased()
            let tl = t.lowercased()
            if d == "返回" || t == "返回" || dl == "back" || tl == "back" || dl == "dismiss" || tl == "dismiss" {
                backBtn = node
            }
        }
    }

    // 去除被其他更长复合提示包含的短重复片段，保留最完整错误原文
    let cleanedTexts = rawTexts.filter { cand in
        !rawTexts.contains(where: { other in other.count > cand.count && other.contains(cand) })
    }
    let errMsg = (cleanedTexts.isEmpty ? rawTexts : cleanedTexts).joined(separator: " / ")

    var dismissed = false
    if dismissIfPresent, let btn = backBtn {
        _ = axPress(btn)
        dismissed = waitUntil(timeoutSec: 2.0, intervalMs: 80) {
            var left: [AXUIElement] = []
            for pane in collectNonSidebarPanes(win) {
                axFindAll(pane, maxDepth: 24, pred: { axString($0, "AXIdentifier") == "chat.failedTurnErrorView" }, out: &left)
            }
            return left.isEmpty
        }
    }
    return (true, errMsg.isEmpty ? nil : errMsg, dismissed)
}

func dismissBackupCardIfPresent(_ win: AXUIElement) -> Bool {
    var groups: [AXUIElement] = []
    axFindAll(win, maxDepth: 16, pred: { axString($0, kAXRoleAttribute) == "AXGroup" }, out: &groups)
    for g in groups {
        var texts: [String] = []
        collectContentTexts(g, maxDepth: 3, out: &texts)
        let joined = texts.joined(separator: " ")
        let isBackup = joined.contains("无法完成备份") || joined.contains("备份上限") ||
            joined.lowercased().contains("continue without a backup")
        if isBackup {
            if let contBtn = axFind(g, maxDepth: 4, pred: { el in
                guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
                let id = axString(el, "AXIdentifier")
                let d = axString(el, kAXDescriptionAttribute)
                return id == "tab_stop_继续" || id == "tab_stop_Continue" || d == "继续" || d == "Continue"
            }) {
                _ = axPress(contBtn)
                usleep(300_000)
                return true
            }
        }
    }
    return false
}

/// 后台写入提示词并单次点击发送（绝不二次点击防重复派发；超时未清空带 maybe_sent 标志）。
func writeAndSendPrompt(_ win: AXUIElement, prompt: String) -> (ok: Bool, backupSkipped: Bool, maybeSent: Bool, error: String?) {
    guard let ta = findComposerTextArea(win) else {
        return (false, false, false, "未找到 Gemini.app 输入框(AXTextArea)")
    }
    var writeOk = false
    for _ in 0..<2 {
        let err = AXUIElementSetAttributeValue(ta, kAXValueAttribute as CFString, prompt as CFTypeRef)
        usleep(180_000)
        let rb = axString(ta, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        if err == .success && !rb.isEmpty {
            writeOk = true
            break
        }
        usleep(150_000)
    }
    guard writeOk else {
        return (false, false, false, "后台写入 AXValue 失败，请检查辅助功能授权")
    }

    let sendReady = waitUntil(timeoutSec: 3.0, intervalMs: 60) {
        guard let sb = findSendButton(win) else { return false }
        return axBool(sb, kAXEnabledAttribute) ?? false
    }
    guard sendReady, let sendBtn = findSendButton(win) else {
        return (false, false, false, "未找到可用的发送按钮(send_button)")
    }

    _ = axPress(sendBtn)
    usleep(350_000)
    let backupSkipped = dismissBackupCardIfPresent(win)

    let submitted = waitUntil(timeoutSec: 6.0, intervalMs: 100) {
        if findStopButton(win) != nil { return true }
        if let ta2 = findComposerTextArea(win) {
            return axString(ta2, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        return true
    }
    if !submitted {
        return (false, backupSkipped, true, "点击发送后输入框未清空（MAYBE_SENT），为防止重复发送已停止重试")
    }
    return (true, backupSkipped, false, nil)
}

// MARK: - Deep Research & Canvas Native Controls

func isDeepResearchToolActive(_ win: AXUIElement) -> Bool {
    if let ta = findComposerTextArea(win) {
        let desc = axString(ta, kAXDescriptionAttribute)
        if desc.contains("你想研究什么") || desc.lowercased().contains("what do you want to research") {
            return true
        }
    }
    return axFind(win, maxDepth: 16, pred: { el in
        let d = axString(el, kAXDescriptionAttribute)
        let t = axString(el, kAXTitleAttribute)
        return (d.contains("移除工具") || d.contains("移除此选择") || d.lowercased().contains("remove tool")) &&
            (d.lowercased().contains("deep research") || t.lowercased().contains("deep research") || d.contains("研究") || t.contains("研究"))
    }) != nil
}

func activateDeepResearchTool(_ axApp: AXUIElement, _ win: AXUIElement) -> Bool {
    if isDeepResearchToolActive(win) { return true }

    if let attachBtn = axFind(win, maxDepth: 18, pred: { el in
        let role = axString(el, kAXRoleAttribute)
        guard role == "AXButton" || role == "AXMenuButton" || role == "AXPopUpButton" else { return false }
        let d = axString(el, kAXDescriptionAttribute).lowercased()
        let t = axString(el, kAXTitleAttribute).lowercased()
        let h = axString(el, kAXHelpAttribute).lowercased()
        let id = axString(el, "AXIdentifier").lowercased()
        return d == "附加" || d == "attach" || d.contains("工具") || d.contains("tools") ||
            t.contains("deep research") || h.contains("deep research") || id.contains("tool_picker")
    }) {
        _ = axPress(attachBtn)
        usleep(350_000)

        let searchRoots: [AXUIElement] = [win, axApp]
        for root in searchRoots {
            if let drItem = axFind(root, maxDepth: 16, pred: { el in
                let role = axString(el, kAXRoleAttribute)
                guard role == "AXMenuItem" || role == "AXButton" || role == "AXCheckBox" || role == "AXRow" else { return false }
                let t = axString(el, kAXTitleAttribute).lowercased()
                let d = axString(el, kAXDescriptionAttribute).lowercased()
                return t.contains("deep research") || d.contains("deep research") ||
                    t.contains("深度研究") || d.contains("深度研究") || t == "研究"
            }) {
                _ = axPress(drItem)
                let ok = waitUntil(timeoutSec: 3.0, intervalMs: 100) { isDeepResearchToolActive(win) }
                if ok { return true }
            }
        }
    }

    if let menuDr = findMenuItem(axApp, titles: ["Deep Research", "深度研究"]) {
        _ = axPress(menuDr)
        return waitUntil(timeoutSec: 3.0, intervalMs: 100) { isDeepResearchToolActive(win) }
    }
    return isDeepResearchToolActive(win)
}

func collectSubStaticTexts(_ root: AXUIElement, maxDepth: Int = 4, depth: Int = 0, out: inout [String]) {
    if depth > maxDepth { return }
    if depth > 0 {
        let role = axString(root, kAXRoleAttribute)
        if role == "AXStaticText" {
            let v = cleanAxText(axString(root, kAXValueAttribute))
            let d = cleanAxText(axString(root, kAXDescriptionAttribute))
            let t = cleanAxText(axString(root, kAXTitleAttribute))
            let picked = !v.isEmpty ? v : (!d.isEmpty ? d : t)
            if !picked.isEmpty { out.append(picked) }
        }
    }
    for c in axChildren(root) {
        collectSubStaticTexts(c, maxDepth: maxDepth, depth: depth + 1, out: &out)
    }
}

func axFindDeepResearchButton(_ root: AXUIElement, maxDepth: Int = 34, depth: Int = 0, pred: (AXUIElement) -> Bool) -> AXUIElement? {
    if depth > maxDepth { return nil }
    let role = axString(root, kAXRoleAttribute)
    if role == "AXOutline" || role == "AXMenuBar" { return nil }
    if pred(root) { return root }
    for c in axChildren(root) {
        if let found = axFindDeepResearchButton(c, maxDepth: maxDepth, depth: depth + 1, pred: pred) {
            return found
        }
    }
    return nil
}

func findDeepResearchControlButton(
    _ win: AXUIElement,
    idSubstrings: [String],
    textPrefixes: [String],
    excludeTokens: [String] = []
) -> AXUIElement? {
    let matcher: (AXUIElement) -> Bool = { el in
        let role = axString(el, kAXRoleAttribute)
        if role == "AXButton" || role == "AXLink" {
            guard axBool(el, kAXEnabledAttribute) != false else { return false }
        } else if role == "AXGroup" {
            guard axBool(el, kAXEnabledAttribute) != false,
                  supportsAXPress(el),
                  !hasChildButton(el) else { return false }
        } else {
            return false
        }

        if isPersistentUiChromeButton(el) { return false }

        let id = cleanAxText(axString(el, "AXIdentifier"))
        let idLow = id.lowercased()

        var candidates: [String] = []
        for attr in [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute, kAXHelpAttribute] {
            let cleaned = cleanAxText(axString(el, attr))
            if !cleaned.isEmpty { candidates.append(cleaned) }
        }

        var subTexts: [String] = []
        collectSubStaticTexts(el, maxDepth: 4, out: &subTexts)
        candidates.append(contentsOf: subTexts)
        if subTexts.count >= 2 {
            let joinedSpace = subTexts.joined(separator: " ")
            let joinedTight = subTexts.joined(separator: "")
            if !joinedSpace.isEmpty { candidates.append(joinedSpace) }
            if !joinedTight.isEmpty && joinedTight != joinedSpace { candidates.append(joinedTight) }
        }

        if !excludeTokens.isEmpty {
            let combinedLow = ([id] + candidates).joined(separator: " ").lowercased()
            if excludeTokens.contains(where: { combinedLow.contains($0) }) {
                return false
            }
        }

        if !idLow.isEmpty && idSubstrings.contains(where: { idLow == $0 || idLow.contains($0) }) {
            return true
        }

        for cand in candidates {
            if cand.count > 28 { continue }
            let low = cand.lowercased()
            if textPrefixes.contains(where: { low == $0 || low.hasPrefix($0) }) {
                return true
            }
        }
        return false
    }

    let panes = collectNonSidebarPanes(win)
    for pane in panes {
        if let found = axFindDeepResearchButton(pane, maxDepth: 34, pred: matcher) {
            return found
        }
    }
    if panes.contains(where: { CFEqual($0, win) }) {
        return nil
    }
    return axFindDeepResearchButton(win, maxDepth: 34, pred: matcher)
}

func findStartResearchButton(_ win: AXUIElement) -> AXUIElement? {
    return findDeepResearchControlButton(
        win,
        idSubstrings: [
            "tab_stop_开始研究",
            "tab_stop_start research",
            "deep_research_confirm",
            "start_research",
        ],
        textPrefixes: [
            "开始研究",
            "启动研究",
            "开始深度研究",
            "start research",
            "start deep research",
            "begin research",
        ],
        excludeTokens: ["without", "不使用", "try again", "重试"]
    )
}

func findEditPlanButton(_ win: AXUIElement) -> AXUIElement? {
    return findDeepResearchControlButton(
        win,
        idSubstrings: [
            "tab_stop_修改计划",
            "tab_stop_edit plan",
            "deep_research_edit",
            "edit_plan",
        ],
        textPrefixes: [
            "修改计划",
            "编辑计划",
            "修改研究计划",
            "edit plan",
            "edit the research plan",
            "edit research plan",
        ]
    )
}

func isDeepResearchStillRunning(_ win: AXUIElement) -> Bool {
    if findStopButton(win) != nil { return true }
    // 若无 stop_button 且 Canvas 入口芯片已生成，说明研究已完成并折叠进 Canvas，不再被残留聊天文本误判为运行中
    if hasCanvasEntryChip(win) { return false }
    let texts = collectNonSidebarContentTexts(win, maxDepth: 28)
    let tail = texts.suffix(10).joined(separator: " ").lowercased()
    let markers = [
        "正在研究",
        "正在研究网站",
        "正在加载研究计划",
        "researching",
        "loading research plan",
    ]
    guard markers.contains(where: { tail.contains($0) }) else { return false }
    // 若无 stop_button 且「开始研究」按钮仍在可点击态，说明末段仅是计划卡片内的静态文案，并非正在执行
    return findStartResearchButton(win) == nil
}

func extractDeepResearchPlanText(_ win: AXUIElement) -> String {
    let winTitle = axString(win, kAXTitleAttribute)
    let isolatedToolChips: Set<String> = ["研究", "research", "deep research", "深度研究"]
    let rawTexts = collectNonSidebarContentTexts(win, maxDepth: 32)
    let filtered = rawTexts.compactMap { raw -> String? in
        let cleaned = cleanAxText(raw)
        if cleaned.isEmpty { return nil }
        if isUiChromeNoise(cleaned, winTitle: winTitle) { return nil }
        if isolatedToolChips.contains(cleaned.lowercased()) { return nil }
        return cleaned
    }
    return filtered.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
}

/// 三级生效校验点击 Deep Research「开始研究」按钮（axPress -> 重抓焦点再按 -> confirmButtonQuery 发送“开始研究”兜底）。
func triggerStartResearchWithVerification(_ axApp: AXUIElement, _ win: AXUIElement) -> (ok: Bool, method: String, error: String?) {
    _ = axApp
    func isStarted() -> Bool {
        return findStartResearchButton(win) == nil || isDeepResearchStillRunning(win) || hasCanvasEntryChip(win)
    }

    // Step 1: 静默设为主窗并对当前 startBtn 执行 axPress + 3.0s 生效校验
    if let startBtn = findStartResearchButton(win) {
        setAppMainWindowQuietly(win)
        _ = axPress(startBtn)
        if waitUntil(timeoutSec: 3.0, intervalMs: 120, cond: { isStarted() }) {
            return (true, "ax_press_primary", nil)
        }
    } else if isStarted() {
        return (true, "ax_press_primary", nil)
    }

    // Step 2: 重抓最新按钮句柄（防 SwiftUI 重绘句柄失效），设焦点后再按；失败时尝试向内部 maxDepth=3 首个可按子元素执行 axPress
    if let freshBtn = findStartResearchButton(win) {
        setAppMainWindowQuietly(win)
        _ = AXUIElementSetAttributeValue(freshBtn, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        usleep(80_000)
        let pressErr = axPress(freshBtn)
        if pressErr != .success {
            var innerPressable: AXUIElement? = nil
            for child in axChildren(freshBtn) {
                if let hit = axFind(child, maxDepth: 2, pred: { supportsAXPress($0) }) {
                    innerPressable = hit
                    break
                }
            }
            if let inner = innerPressable {
                _ = axPress(inner)
            }
        }
        if waitUntil(timeoutSec: 3.5, intervalMs: 120, cond: { isStarted() }) {
            return (true, "ax_press_focused_retry", nil)
        }
    } else if isStarted() {
        return (true, "ax_press_focused_retry", nil)
    }

    // Step 3: 官方 confirmButtonQuery 协议级兜底——发送“开始研究” + 5.0s 生效校验
    if findStartResearchButton(win) != nil && findComposerTextArea(win) != nil {
        let fallbackSend = writeAndSendPrompt(win, prompt: "开始研究")
        if fallbackSend.ok || fallbackSend.maybeSent {
            if waitUntil(timeoutSec: 5.0, intervalMs: 150, cond: { isStarted() }) {
                return (true, "confirm_query_fallback", nil)
            }
        }
    } else if isStarted() {
        return (true, "confirm_query_fallback", nil)
    }

    return (false, "none", "已定位 Deep Research 开始研究按钮但三次触发均未生效")
}

func extractCanvasContent(_ win: AXUIElement, preferCode: Bool) -> (content: String?, mode: String?) {
    // 1. 若右侧 Canvas 尚未打开，点击 canvas-entry-chip 或 canvas-open-button 展开
    let hasCanvasPanel = axFind(win, maxDepth: 24, pred: { el in
        let id = axString(el, "AXIdentifier")
        return id == "canvas-panel-title" || id == "canvas-close-button"
    }) != nil

    if !hasCanvasPanel {
        if let entry = axFind(win, maxDepth: 28, pred: { el in
            let id = axString(el, "AXIdentifier")
            return id == "canvas-entry-chip" || id == "canvas-open-button"
        }) {
            _ = axPress(entry)
            _ = waitUntil(timeoutSec: 4.0, intervalMs: 120) {
                axFind(win, maxDepth: 24, pred: { el in
                    let id = axString(el, "AXIdentifier")
                    return id == "canvas-panel-title" || id == "canvas-close-button"
                }) != nil
            }
            usleep(250_000)
        }
    }

    var actualMode = "document"
    if preferCode {
        if let codeBtn = axFind(win, maxDepth: 18, pred: { el in
            let id = axString(el, "AXIdentifier")
            let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
            return id == "canvas-code-button" || t == "代码" || t.lowercased() == "code" || d == "代码" || d.lowercased() == "code"
        }) {
            _ = axPress(codeBtn)
            usleep(350_000)
            actualMode = "code"
        } else if let toggleBtn = axFind(win, maxDepth: 18, pred: { axString($0, "AXIdentifier") == "canvas-code-preview-toggle" }) {
            _ = axPress(toggleBtn)
            usleep(350_000)
            actualMode = "code"
        }
    }

    var extracted: String? = nil

    // 2. 优先读取 Canvas 源码编辑器（Source editor / 源代码编辑器）
    if let editor = axFind(win, maxDepth: 22, pred: { el in
        guard axString(el, kAXRoleAttribute) == "AXTextArea" else { return false }
        let d = axString(el, kAXDescriptionAttribute)
        let h = axString(el, kAXHelpAttribute)
        return d.contains("源代码编辑器") || d.lowercased().contains("source editor") || h.lowercased().contains("source")
    }) {
        let val = axString(editor, kAXValueAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
        if !val.isEmpty {
            extracted = val
            actualMode = "code"
        }
    }

    // 3. 回退：定位包含 canvas-close-button 的右侧面板读取全部静态文本
    if extracted == nil {
        if let closeBtn = axFind(win, maxDepth: 18, pred: { axString($0, "AXIdentifier") == "canvas-close-button" }) {
            var panel = axParent(closeBtn)
            for _ in 0..<4 {
                guard let cur = panel, !CFEqual(cur, win) else { break }
                var texts: [String] = []
                collectContentTexts(cur, maxDepth: 20, out: &texts)
                let joined = texts.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
                if joined.count >= 40 {
                    extracted = joined
                    break
                }
                panel = axParent(cur)
            }
        }
    }

    // 4. 提取完成后点击 canvas-close-button 收起面板保持界面整洁
    if let closeBtn = axFind(win, maxDepth: 18, pred: { axString($0, "AXIdentifier") == "canvas-close-button" }) {
        _ = axPress(closeBtn)
        usleep(180_000)
    }

    return (extracted, extracted == nil ? nil : actualMode)
}

// MARK: - Confirmation Card Extraction, Auto-Expand & Verified Action

struct ConfirmationCardMatch {
    var category: String
    var actionLabel: String?
    var canApprove: Bool
    var canDeny: Bool
}

struct ConfirmationCardInspection {
    var title: String?
    var body: String?
    var sha256: String?
    var truncated: Bool
    var category: String?
    var approvedTool: String?
    var deniedTool: String?
}

func matchToolConfirmationTitle(_ text: String) -> String? {
    let patterns = [
        #"^要运行\s*[“「『"]([^”」』"\r\n]+)[”」』"]\s*吗\s*[?？]$"#,
        #"^要允许\s*Gemini\s*运行\s*[“「『"]([^”」』"\r\n]+)[”」』"]\s*吗\s*[?？]$"#,
        #"^(?:Do you want to run|Run|Allow\s+Gemini\s+to\s+run)\s+[“"]([^”"\r\n]+)[”"]\s*[?？]$"#,
    ]
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    for pat in patterns {
        if let rx = try? NSRegularExpression(pattern: pat, options: [.caseInsensitive]),
           let m = rx.firstMatch(in: trimmed, range: NSRange(trimmed.startIndex..., in: trimmed)),
           let r = Range(m.range(at: 1), in: trimmed) {
            return String(trimmed[r])
        }
    }
    return nil
}

/// 统一识别 Gemini.app 全部 7 类确认卡 / Sheet 标题，并判定允许与拒绝操作边界。
func classifyConfirmationTitle(_ text: String) -> ConfirmationCardMatch? {
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty, trimmed.count <= 280 else { return nil }
    let norm = trimmed.replacingOccurrences(of: "’", with: "'")
    let low = norm.lowercased()

    // 1. 工具运行卡（find_folders 归类为 folder_access）
    if let toolName = matchToolConfirmationTitle(trimmed) {
        let cat = toolName.lowercased() == "find_folders" ? "folder_access" : "tool_execution"
        return ConfirmationCardMatch(category: cat, actionLabel: toolName, canApprove: true, canDeny: true)
    }

    // 2. 支付结账 / 账号身份验证 2FA（静默不触碰）
    let paymentAuthHits = [
        "结账", "购买授权", "付款确认", "确认支付", "验证你的身份", "身份验证", "双重验证", "二次验证", "共享密码",
        "google pay", "google wallet", "check out", "checkout", "verify it's you", "verify your identity",
        "two-factor", "2fa", "sign in to continue", "confirm payment",
    ]
    if paymentAuthHits.contains(where: { low.contains($0) }) {
        return ConfirmationCardMatch(category: "payment_auth", actionLabel: nil, canApprove: false, canDeny: false)
    }

    // 3. 用户 UI 管理删除 / 移除 / 重置 / 停止确认框（静默不触碰）
    let uiDialogHits = [
        "要删除此对话吗", "删除此对话", "删除对话", "移除关联文件夹", "移除文件夹", "重置 mcp", "停止任务", "确认删除", "清空聊天记录",
        "delete this chat", "delete conversation", "delete this conversation", "remove linked folder",
        "remove folder", "reset mcp", "stop task", "confirm delete",
    ]
    if uiDialogHits.contains(where: { low.contains($0) }) {
        return ConfirmationCardMatch(category: "user_ui_dialog", actionLabel: nil, canApprove: false, canDeny: false)
    }

    // 4. 外发 Apple 信息 / 邮件发送确认（仅允许拒绝，禁止自动放行）
    let outboundHits = [
        "使用 apple 的“信息”应用发送", "使用 apple 的\"信息\"应用发送", "使用“信息”应用发送",
        "发送此消息", "发送此邮件", "发送短信", "通过信息发送", "通过邮件发送",
        "send message via messages", "send this message", "send with apple messages",
        "send via messages", "send this email", "send email via mail",
    ]
    if outboundHits.contains(where: { low.contains($0) }) {
        return ConfirmationCardMatch(category: "outbound_message", actionLabel: "outbound_message", canApprove: false, canDeny: true)
    }

    // 5. 精确备份降级确认卡
    let backupHits = [
        "无法完成备份", "备份上限", "跳过备份", "在没有备份的情况下继续",
        "continue without a backup", "unable to complete backup", "backup limit", "cannot complete backup",
    ]
    if backupHits.contains(where: { low.contains($0) }) {
        return ConfirmationCardMatch(category: "backup_fallback", actionLabel: "backup_fallback", canApprove: true, canDeny: true)
    }

    // 6. 文件夹访问 / 控制 / find_folders
    let isNetworkOrMcpTitle = [
        "访问网络", "网络访问", "访问网站", "打开网页", "浏览器", "canvas", "mcp",
        "access the network", "network access", "internet access", "access the web", "access the internet",
        "website", "site", "browser", "http://", "https://",
    ].contains(where: { low.contains($0) })
    if !isNetworkOrMcpTitle {
        let folderAccessPrefix = low.contains("要允许 gemini 访问") || low.contains("允许 gemini 访问") ||
            low.contains("允许访问") || low.contains("allow gemini to access")
        let folderAccessObject = low.contains("文件") || low.contains("目录") ||
            low.contains("files") || low.contains("folder") || low.contains("directory") ||
            trimmed.contains("“") || trimmed.contains("\"")
        let folderHits = [
            "查看和控制", "授予文件夹访问", "文件夹访问权限", "访问此文件夹", "find_folders",
            "allow gemini to access files", "allow gemini to access folder", "allow gemini to access directory",
            "allow access to folder", "allow access to files", "view and control", "grant folder access",
        ]
        if (folderAccessPrefix && folderAccessObject) || folderHits.contains(where: { low.contains($0) }) {
            return ConfirmationCardMatch(category: "folder_access", actionLabel: "folder_access", canApprove: true, canDeny: true)
        }
    }

    // 7a. 网络 / 内置浏览器 / Canvas 代码预览
    let networkBrowserHits = [
        "访问网络", "网络访问", "连接到网络", "联网权限", "访问网站", "打开网页", "内置浏览器", "浏览器访问", "访问此站点",
        "canvas 代码预览", "运行 canvas", "canvas 预览", "允许 canvas",
        "access the network", "network access", "internet access", "allow gemini to access the web",
        "allow gemini to access the internet", "open website", "visit website", "browser access",
        "allow site access", "canvas code preview", "run canvas", "canvas preview",
    ]
    if networkBrowserHits.contains(where: { low.contains($0) }) {
        return ConfirmationCardMatch(category: "network_browser", actionLabel: "network_browser", canApprove: true, canDeny: true)
    }

    // 7b. 本地 MCP 启动 / Computer Use 桌面控制
    let mcpComputerUseHits = [
        "启动 mcp", "运行 mcp", "连接 mcp", "本地 mcp", "mcp 服务器", "mcp 工具",
        "控制电脑", "桌面控制", "控制此应用", "允许控制", "computer use",
        "start mcp", "run mcp", "connect to mcp", "mcp server", "local mcp",
        "control your computer", "control this app", "desktop control",
    ]
    if mcpComputerUseHits.contains(where: { low.contains($0) }) {
        return ConfirmationCardMatch(category: "mcp_computer_use", actionLabel: "mcp_computer_use", canApprove: true, canDeny: true)
    }

    return nil
}

func normalizedButtonLabels(_ el: AXUIElement) -> (id: String, labels: [String]) {
    let id = axString(el, "AXIdentifier")
        .trimmingCharacters(in: .whitespacesAndNewlines)
        .replacingOccurrences(of: "’", with: "'")
    let t = axString(el, kAXTitleAttribute)
        .trimmingCharacters(in: .whitespacesAndNewlines)
        .replacingOccurrences(of: "’", with: "'")
    let d = axString(el, kAXDescriptionAttribute)
        .trimmingCharacters(in: .whitespacesAndNewlines)
        .replacingOccurrences(of: "’", with: "'")
    return (id, [t, d].filter { !$0.isEmpty })
}

func isAlwaysAllowButton(_ el: AXUIElement) -> Bool {
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let (id, labels) = normalizedButtonLabels(el)
    let idLow = id.lowercased()
    if idLow == "tab_stop_始终允许" || idLow == "tab_stop_always allow" || idLow == "tab_stop_always_allow" {
        return true
    }
    return labels.contains { lbl in
        let low = lbl.lowercased()
        return lbl == "始终允许" || low == "always allow" || lbl.hasPrefix("始终允许") || low.hasPrefix("always allow")
    }
}

func isAllowOnceButton(_ el: AXUIElement) -> Bool {
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    if isAlwaysAllowButton(el) { return false }
    let (id, labels) = normalizedButtonLabels(el)
    let idLow = id.lowercased()
    let allowIds: Set<String> = [
        "tab_stop_允许",
        "tab_stop_允许一次",
        "tab_stop_allow",
        "tab_stop_allow once",
        "tab_stop_allow_once",
        "tab_stop_继续",
        "tab_stop_continue",
    ]
    if allowIds.contains(idLow) { return true }
    let exactSet: Set<String> = ["允许", "允许一次", "allow", "allow once", "继续", "continue"]
    return labels.contains { exactSet.contains($0.lowercased()) }
}

func isDenyButton(_ el: AXUIElement) -> Bool {
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let (id, labels) = normalizedButtonLabels(el)
    let idLow = id.lowercased()
    let denyIds: Set<String> = [
        "tab_stop_拒绝",
        "tab_stop_不允许",
        "tab_stop_deny",
        "tab_stop_don't allow",
        "tab_stop_dont allow",
        "tab_stop_dont_allow",
    ]
    if denyIds.contains(idLow) { return true }
    let exactSet: Set<String> = ["拒绝", "不允许", "deny", "don't allow", "dont allow"]
    return labels.contains { exactSet.contains($0.lowercased()) }
}

func isShowDetailsButton(_ el: AXUIElement) -> Bool {
    let role = axString(el, kAXRoleAttribute)
    guard (role == "AXButton" || role == "AXDisclosureTriangle"),
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let (id, labels) = normalizedButtonLabels(el)
    let val = axString(el, kAXValueAttribute)
        .trimmingCharacters(in: .whitespacesAndNewlines)
        .replacingOccurrences(of: "’", with: "'")
    let allLabels = labels + (val.isEmpty ? [] : [val])
    // 已展开态（隐藏详情/收起/Hide details/Show less）严禁重复点击折叠
    for lbl in allLabels {
        let low = lbl.lowercased()
        if low.contains("隐藏") || low.contains("收起") || low.contains("hide") || low.contains("less") || low.contains("collapse") {
            return false
        }
    }
    if id.uppercased() == "REMY_CONFIRMATION_CARD_SHOW_DETAILS" {
        return true
    }
    let prefixes = [
        "显示详情", "展开", "展开详情", "查看详情",
        "show details", "see more", "show more", "expand",
    ]
    return allLabels.contains { lbl in
        let low = lbl.lowercased()
        return prefixes.contains(where: { low == $0 || low.hasPrefix($0) })
    }
}

func isPersistentUiChromeButton(_ el: AXUIElement) -> Bool {
    let (id, labels) = normalizedButtonLabels(el)
    let idLow = id.lowercased()
    let persistentIds: Set<String> = [
        "send_button",
        "stop_button",
        "mic_button",
        "stc_button",
        "tempchat_button",
        "tab_stop_model_selector",
        "copy-button",
        "sidebar_toggle",
        "canvas-close-button",
    ]
    if persistentIds.contains(idLow) { return true }
    let persistentPrefixes = [
        "chat-input-mode-",
        "sidebar.",
        "thumb-up-",
        "thumb-down-",
        "zero_state_",
    ]
    if persistentPrefixes.contains(where: { idLow.hasPrefix($0) }) { return true }
    let chromeLabelHits = ["移除工具", "移除此选择", "remove tool", "remove selection", "remove this selection"]
    return labels.contains { lbl in
        let low = lbl.lowercased()
        return chromeLabelHits.contains(where: { low.contains($0) })
    }
}

func isCardActionButton(_ el: AXUIElement) -> Bool {
    if isPersistentUiChromeButton(el) { return false }
    if isAllowOnceButton(el) || isAlwaysAllowButton(el) || isDenyButton(el) { return true }
    guard axString(el, kAXRoleAttribute) == "AXButton",
          axBool(el, kAXEnabledAttribute) == true else { return false }
    let (_, labels) = normalizedButtonLabels(el)
    let keywords = [
        "拒绝", "不允许", "deny", "don't allow", "取消", "cancel", "继续", "continue",
        "结账", "check out", "登录", "sign in", "验证", "verify", "购买", "pay",
        "发送", "send", "删除", "delete", "移除", "remove", "重置", "reset", "停止", "stop",
    ]
    return labels.contains { lbl in
        let low = lbl.lowercased()
        return !low.isEmpty && keywords.contains(where: { low == $0 || low.contains($0) })
    }
}

func inspectConfirmationCard(
    _ win: AXUIElement,
    approveIfVerified: Bool,
    expectedCardSha256: String? = nil,
    sidebarNeedsAttention: Bool = false,
    preferAlwaysAllow: Bool = false,
    denyIfVerified: Bool = false
) -> ConfirmationCardInspection {
    let content = findContentContainer(win)

    // 优先收集挂接在窗口上的活跃 AXSheet / AXDialog，再收集主内容区内联确认卡
    var sheetRoots: [AXUIElement] = []
    if let sheetsAttr = axAttr(win, "AXSheets") as? [AXUIElement] {
        for s in sheetsAttr where !sheetRoots.contains(where: { CFEqual($0, s) }) {
            sheetRoots.append(s)
        }
    }
    var foundSheets: [AXUIElement] = []
    axFindAll(win, maxDepth: 6, pred: { el in
        let r = axString(el, kAXRoleAttribute)
        let s = axString(el, kAXSubroleAttribute)
        return r == "AXSheet" || s == "AXDialog" || s == "AXSystemDialog"
    }, out: &foundSheets)
    for s in foundSheets where !sheetRoots.contains(where: { CFEqual($0, s) }) {
        sheetRoots.append(s)
    }

    func collectTitleCandidates(in root: AXUIElement, maxDepth: Int) -> [AXUIElement] {
        var found: [AXUIElement] = []
        axFindAll(root, maxDepth: maxDepth, pred: { el in
            let role = axString(el, kAXRoleAttribute)
            guard role == "AXStaticText" || role == "AXHeading" else { return false }
            let candidates = [
                axString(el, kAXValueAttribute),
                axString(el, kAXTitleAttribute),
                axString(el, kAXDescriptionAttribute),
            ]
            return candidates.contains { classifyConfirmationTitle($0) != nil }
        }, out: &found)
        return found
    }

    var candidates: [(titleEl: AXUIElement, scopeSheet: AXUIElement?)] = []
    for sheet in sheetRoots.reversed() {
        for el in collectTitleCandidates(in: sheet, maxDepth: 12).reversed() {
            candidates.append((el, sheet))
        }
    }
    for el in collectTitleCandidates(in: content, maxDepth: 18).reversed() {
        if !candidates.contains(where: { CFEqual($0.titleEl, el) }) {
            candidates.append((el, nil))
        }
    }

    guard !candidates.isEmpty else {
        return ConfirmationCardInspection(title: nil, body: nil, sha256: nil, truncated: false, category: nil, approvedTool: nil, deniedTool: nil)
    }

    let uiLabelNoise: Set<String> = [
        "允许", "允许一次", "Allow", "Allow once", "Allow Once",
        "拒绝", "不允许", "Deny", "Don't allow", "Don’t allow", "Don't Allow", "Don’t Allow",
        "取消", "Cancel",
        "始终允许", "Always Allow", "Always allow",
        "继续", "Continue",
        "显示详情", "隐藏详情", "展开", "收起",
        "Show details", "Show Details", "Hide details", "Hide Details",
        "See more", "See More", "Show less", "Show Less",
    ]

    // 倒序查找最新一张存在活跃交互按钮的真实确认卡 / Sheet，忽略纯对话正文或历史已消亡卡片残留
    for cand in candidates {
        let titleEl = cand.titleEl
        let scopeSheet = cand.scopeSheet
        let rawTitle = [
            axString(titleEl, kAXValueAttribute),
            axString(titleEl, kAXTitleAttribute),
            axString(titleEl, kAXDescriptionAttribute),
        ].first { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty } ?? ""
        guard let match = classifyConfirmationTitle(rawTitle) else { continue }

        var cardContainer = axParent(titleEl)
        var resolvedContainer: AXUIElement? = nil
        var allowOnceBtn: AXUIElement? = nil
        var alwaysAllowBtn: AXUIElement? = nil
        var denyBtn: AXUIElement? = nil
        var hasActionBtn = false

        for _ in 0..<6 {
            guard let container = cardContainer,
                  !CFEqual(container, win),
                  !CFEqual(container, content) else { break }

            // 非 Sheet 场景下禁止爬升至整页对话滚动区或包含输入框的祖先容器，防止捕获常驻按钮或污染正文
            if scopeSheet == nil {
                if axString(container, kAXRoleAttribute) == "AXScrollArea" ||
                    axFind(container, maxDepth: 4, pred: { axString($0, kAXRoleAttribute) == "AXTextArea" }) != nil {
                    break
                }
            }

            var allowOnceBtns: [AXUIElement] = []
            var alwaysAllowBtns: [AXUIElement] = []
            var denyBtns: [AXUIElement] = []
            axFindAll(container, maxDepth: 5, pred: isAllowOnceButton, out: &allowOnceBtns)
            axFindAll(container, maxDepth: 5, pred: isAlwaysAllowButton, out: &alwaysAllowBtns)
            axFindAll(container, maxDepth: 5, pred: isDenyButton, out: &denyBtns)

            // 超过单个卡片的同类按钮数，说明已爬升至多卡祖先容器，立即停止
            if allowOnceBtns.count > 1 || alwaysAllowBtns.count > 1 || denyBtns.count > 1 {
                break
            }

            if !allowOnceBtns.isEmpty || !alwaysAllowBtns.isEmpty || !denyBtns.isEmpty {
                resolvedContainer = container
                allowOnceBtn = allowOnceBtns.first
                alwaysAllowBtn = alwaysAllowBtns.first
                denyBtn = denyBtns.first
                hasActionBtn = true
                break
            }

            var actionBtns: [AXUIElement] = []
            axFindAll(container, maxDepth: 5, pred: isCardActionButton, out: &actionBtns)
            if !actionBtns.isEmpty {
                resolvedContainer = container
                hasActionBtn = true
                break
            } else if let sheet = scopeSheet, CFEqual(container, sheet) {
                resolvedContainer = container
            }

            if let sheet = scopeSheet, CFEqual(container, sheet) {
                break
            }
            cardContainer = axParent(container)
        }

        // 严格校验活跃卡片态，防止误命中历史已完成卡片或纯文本回复
        if match.canApprove {
            guard allowOnceBtn != nil || alwaysAllowBtn != nil || denyBtn != nil else { continue }
        } else if match.canDeny {
            guard denyBtn != nil || hasActionBtn || scopeSheet != nil else { continue }
        } else {
            guard scopeSheet != nil || hasActionBtn || sidebarNeedsAttention else { continue }
        }

        guard let cardBox = resolvedContainer ?? scopeSheet ?? axParent(titleEl),
              !CFEqual(cardBox, win),
              !CFEqual(cardBox, content) else { continue }

        // 仅对允许自动交互的卡片自动展开折叠详情；payment_auth / user_ui_dialog 严格遵循“静默不触碰”不变量
        if match.canApprove || match.canDeny {
            var showDetailBtns: [AXUIElement] = []
            axFindAll(cardBox, maxDepth: 6, pred: isShowDetailsButton, out: &showDetailBtns)
            if let expandBtn = showDetailBtns.first {
                var beforeTexts: [String] = []
                collectContentTexts(cardBox, maxDepth: 6, skipEl: titleEl, out: &beforeTexts)
                if axPress(expandBtn) == .success {
                    _ = waitUntil(timeoutSec: 0.6, intervalMs: 60) {
                        var remBtns: [AXUIElement] = []
                        axFindAll(cardBox, maxDepth: 6, pred: isShowDetailsButton, out: &remBtns)
                        if remBtns.isEmpty { return true }
                        var nowTexts: [String] = []
                        collectContentTexts(cardBox, maxDepth: 6, skipEl: titleEl, out: &nowTexts)
                        return nowTexts.count > beforeTexts.count
                    }
                    usleep(100_000)
                    // 展开后重采按钮引用，避免视图重排导致旧 AX 元素失效
                    var refreshedOnce: [AXUIElement] = []
                    var refreshedAlways: [AXUIElement] = []
                    var refreshedDeny: [AXUIElement] = []
                    axFindAll(cardBox, maxDepth: 6, pred: isAllowOnceButton, out: &refreshedOnce)
                    axFindAll(cardBox, maxDepth: 6, pred: isAlwaysAllowButton, out: &refreshedAlways)
                    axFindAll(cardBox, maxDepth: 6, pred: isDenyButton, out: &refreshedDeny)
                    if refreshedOnce.count <= 1 { allowOnceBtn = refreshedOnce.first ?? allowOnceBtn }
                    if refreshedAlways.count <= 1 { alwaysAllowBtn = refreshedAlways.first ?? alwaysAllowBtn }
                    if refreshedDeny.count <= 1 { denyBtn = refreshedDeny.first ?? denyBtn }
                }
            }
        }

        var texts: [String] = []
        collectContentTexts(cardBox, maxDepth: 6, skipEl: titleEl, out: &texts)
        let cardBodyTexts = texts.filter { t in
            t != rawTitle && !uiLabelNoise.contains(t)
        }

        let fullBody = cardBodyTexts.joined(separator: "\n")
        let maxBodyChars = 16384
        let isTruncated = fullBody.count > maxBodyChars
        let bodyJoined = isTruncated ? String(fullBody.prefix(maxBodyChars)) : fullBody
        let cardSha = sha256Hex("\(rawTitle.trimmingCharacters(in: .whitespacesAndNewlines))\n---\n\(bodyJoined.trimmingCharacters(in: .whitespacesAndNewlines))")

        var approved: String? = nil
        var denied: String? = nil
        if let expected = expectedCardSha256,
           !expected.isEmpty,
           expected.lowercased() == cardSha.lowercased() {
            if denyIfVerified, match.canDeny, let btn = denyBtn {
                if axPress(btn) == .success {
                    denied = match.actionLabel ?? match.category
                }
            } else if approveIfVerified, match.canApprove, !isTruncated {
                // 未传 --prefer-always-allow 时严禁回退点击“始终允许”
                let targetBtn: AXUIElement? = preferAlwaysAllow ? (alwaysAllowBtn ?? allowOnceBtn) : allowOnceBtn
                if let btn = targetBtn, axPress(btn) == .success {
                    approved = match.actionLabel ?? match.category
                }
            }
        }
        return ConfirmationCardInspection(
            title: rawTitle,
            body: bodyJoined,
            sha256: cardSha,
            truncated: isTruncated,
            category: match.category,
            approvedTool: approved,
            deniedTool: denied
        )
    }

    return ConfirmationCardInspection(title: nil, body: nil, sha256: nil, truncated: false, category: nil, approvedTool: nil, deniedTool: nil)
}

// MARK: - Sidebar Conversation Lookup

func ensureSidebarOpen(_ win: AXUIElement) -> Bool {
    if findSidebarContainer(win) != nil { return true }
    if let toggle = axFind(win, maxDepth: 10, pred: { axString($0, "AXIdentifier") == "sidebar_toggle" }) {
        _ = axPress(toggle)
        return waitUntil(timeoutSec: 2.0, intervalMs: 80) { findSidebarContainer(win) != nil }
    }
    return false
}

func findSidebarConv(_ win: AXUIElement, convId: String) -> (el: AXUIElement, desc: String)? {
    let root = findSidebarContainer(win) ?? win
    guard let btn = axFind(root, maxDepth: 14, pred: { el in
        axString(el, kAXRoleAttribute) == "AXButton" && axString(el, "AXIdentifier") == convId
    }) else { return nil }
    return (btn, axString(btn, kAXDescriptionAttribute))
}

func listSidebarConvIds(_ win: AXUIElement) -> [String] {
    let root = findSidebarContainer(win) ?? win
    var btns: [AXUIElement] = []
    axFindAll(root, maxDepth: 14, pred: { el in
        axString(el, kAXRoleAttribute) == "AXButton" && axString(el, "AXIdentifier").hasPrefix("sidebar.conversation.")
    }, out: &btns)
    return btns.map { axString($0, "AXIdentifier") }
}

/// 精确删除侧边栏中指定 convId 的单条普通对话记录（通过 AXShowMenu 上下文菜单 + 删除确认框，不触碰其他会话）。
func deleteSidebarConversation(_ axApp: AXUIElement, _ win: AXUIElement, convId: String) -> Bool {
    guard convId.hasPrefix("sidebar.conversation."), !convId.isEmpty else { return false }
    _ = ensureSidebarOpen(win)
    guard let target = findSidebarConv(win, convId: convId) else { return true }

    let prevFront = NSWorkspace.shared.frontmostApplication
    defer {
        if let prev = prevFront,
           prev.bundleIdentifier != kGeminiBundleID,
           NSWorkspace.shared.frontmostApplication?.bundleIdentifier == kGeminiBundleID {
            let prevAx = AXUIElementCreateApplication(prev.processIdentifier)
            _ = AXUIElementSetAttributeValue(prevAx, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
            _ = prev.activate(options: [])
        }
    }

    func findContextDeleteMenuItem() -> AXUIElement? {
        func searchIn(_ root: AXUIElement, depth: Int) -> AXUIElement? {
            return axFind(root, maxDepth: depth) { el in
                guard axString(el, kAXRoleAttribute) == "AXMenuItem" else { return false }
                let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
                return t == "删除" || t.lowercased() == "delete"
            }
        }
        if let p = axParent(target.el), let item = searchIn(p, depth: 6) { return item }
        if let item = searchIn(target.el, depth: 6) { return item }
        if let item = searchIn(win, depth: 12) { return item }
        for child in axChildren(axApp) {
            if axString(child, kAXRoleAttribute) == "AXMenuBar" { continue }
            if let item = searchIn(child, depth: 10) { return item }
        }
        return nil
    }

    func findDeleteConfirmButton() -> AXUIElement? {
        var sheets: [AXUIElement] = []
        axFindAll(win, maxDepth: 6, pred: { el in
            let r = axString(el, kAXRoleAttribute)
            let s = axString(el, kAXSubroleAttribute)
            return r == "AXSheet" || s == "AXDialog" || s == "AXSystemDialog"
        }, out: &sheets)
        for c in sheets {
            if let btn = axFind(c, maxDepth: 10, pred: { el in
                guard axString(el, kAXRoleAttribute) == "AXButton" else { return false }
                let id = axString(el, "AXIdentifier")
                let t = axString(el, kAXTitleAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
                let d = axString(el, kAXDescriptionAttribute).trimmingCharacters(in: .whitespacesAndNewlines)
                if t == "取消" || d == "取消" || t.lowercased() == "cancel" || d.lowercased() == "cancel" {
                    return false
                }
                return id == "action-button-1" || t == "删除" || d == "删除" || t.lowercased() == "delete" || d.lowercased() == "delete"
            }) {
                return btn
            }
        }
        return nil
    }

    setAppMainWindowQuietly(win)

    func triggerMenuAsyncAndClickDelete() -> Bool {
        var deleteItem: AXUIElement? = findContextDeleteMenuItem()
        if deleteItem == nil {
            guard let curTarget = findSidebarConv(win, convId: convId) else { return false }
            let targetEl = curTarget.el
            DispatchQueue.global(qos: .userInitiated).async {
                _ = AXUIElementPerformAction(targetEl, "AXShowMenu" as CFString)
            }
            _ = waitUntil(timeoutSec: 2.5, intervalMs: 60) {
                if let item = findContextDeleteMenuItem() {
                    deleteItem = item
                    return true
                }
                return false
            }
        }
        guard let delMenu = deleteItem else { return false }
        usleep(150_000)
        return axPress(delMenu) == .success
    }

    guard triggerMenuAsyncAndClickDelete() else { return false }

    var confirmBtn: AXUIElement? = nil
    _ = waitUntil(timeoutSec: 2.5, intervalMs: 80) {
        if let btn = findDeleteConfirmButton() {
            confirmBtn = btn
            return true
        }
        return false
    }

    if confirmBtn == nil {
        _ = triggerMenuAsyncAndClickDelete()
        _ = waitUntil(timeoutSec: 2.5, intervalMs: 80) {
            if let btn = findDeleteConfirmButton() {
                confirmBtn = btn
                return true
            }
            return false
        }
    }

    if let btn = confirmBtn {
        usleep(150_000)
        _ = axPress(btn)
        let goneFast = waitUntil(timeoutSec: 2.0, intervalMs: 100) {
            findSidebarConv(win, convId: convId) == nil
        }
        if goneFast { return true }
        if let retryBtn = findDeleteConfirmButton() {
            _ = axPress(retryBtn)
        }
    }

    return waitUntil(timeoutSec: 4.0, intervalMs: 120) {
        findSidebarConv(win, convId: convId) == nil
    }
}

func sidebarFlags(_ desc: String) -> (inProgress: Bool, needsAttention: Bool) {
    let low = desc.lowercased()
    let needs = desc.contains("需要注意") || low.contains("needs attention") || desc.contains("需要回应") || low.contains("needs input")
    let busy = desc.contains("进行中") || desc.contains("正在") || low.contains("in progress") || low.contains("running") || low.contains("working")
    return (busy, needs)
}

// MARK: - Subcommands

let args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else {
    emitAndExit(HelperOutput(ok: false, code: 2, error: "用法: gemini-ax-subagent <check|ensure-worker-window|run-temp-chat|run-deep-research|run-canvas|prepare-task-pool|dispatch-task-slot|poll-task-slot|test-model-match|--version|--help>"))
}

func argValue(_ flag: String) -> String? {
    guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else { return nil }
    return args[idx + 1]
}

func hasFlag(_ flag: String) -> Bool {
    return args.contains(flag)
}

if cmd == "--version" || cmd == "-v" {
    emitAndExit(HelperOutput(ok: true, code: 0, version: kHelperVersion, message: "gemini-ax-subagent \(kHelperVersion)"))
}

if cmd == "--help" || cmd == "-h" {
    emitAndExit(HelperOutput(ok: true, code: 0, version: kHelperVersion, message: "用法: gemini-ax-subagent <check|ensure-worker-window|run-temp-chat [--standard-chat] [--delete-chat]|run-deep-research|run-canvas|prepare-task-pool|dispatch-task-slot|poll-task-slot [--approve-verified-card] [--prefer-always-allow] [--deny-card] [--expected-card-sha256 <sha>]|test-model-match|--version|--help>"))
}

// 零 GUI 依赖纯算法自测入口（供本地与 GitHub Actions macOS CI 校验精确模型匹配算法）
if cmd == "test-model-match" {
    let actual = argValue("--actual") ?? ""
    let target = argValue("--target") ?? ""
    let isTask = hasFlag("--task-mode")
    let matched = modelMatchesTarget(actual, target: target, isTaskMode: isTask)
    emitAndExit(HelperOutput(ok: true, code: 0, version: kHelperVersion, model_actual: actual, model_matched: matched))
}

// poll-task-slot 前置 CLI 参数合法性校验（零 GUI 依赖）
if cmd == "poll-task-slot" {
    if (argValue("--conv-id") ?? "").isEmpty {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "poll-task-slot 需要 --conv-id"))
    }
    if hasFlag("--approve-verified-card") && hasFlag("--deny-card") {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "poll-task-slot 不能同时指定 --approve-verified-card 与 --deny-card"))
    }
}

if cmd == "check" {
    let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: kGeminiBundleID)
    let autoLaunch = hasFlag("--ensure-running")
    let trusted = AXIsProcessTrusted()
    var runningApp = getGeminiApp()
    var autoLaunched = false
    if runningApp == nil && autoLaunch && appURL != nil && trusted {
        let launchRes = ensureGeminiRunning(autoLaunch: true)
        runningApp = launchRes.app
        autoLaunched = launchRes.launched
    }
    var winCount = 0
    var curModel = ""
    var caps: [String: Bool] = [:]
    if let app = runningApp, trusted {
        let axApp = AXUIElementCreateApplication(app.processIdentifier)
        let wins = getStandardWindows(axApp)
        winCount = wins.count
        if let mw = wins.first {
            curModel = readModelName(mw)
        }
        caps["new_window"] = findMenuItem(axApp, titles: ["新窗口", "新建窗口", "New Window"]) != nil
        caps["new_temp_chat"] = findMenuItem(axApp, titles: ["发起新的临时对话", "New Temporary Chat"]) != nil
        caps["next_model"] = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) != nil
        caps["switch_to_task"] =
            (findMenuItem(axApp, titles: ["切换到任务", "Switch to Task"]) != nil) ||
            (findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) != nil) ||
            (wins.first.flatMap { axFind($0, maxDepth: 16, pred: { axString($0, "AXIdentifier") == "chat-input-mode-assign" }) } != nil)
        caps["switch_to_chat"] = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) != nil
    }
    emitAndExit(HelperOutput(
        ok: appURL != nil && trusted,
        code: (appURL != nil && trusted) ? 0 : (trusted ? 11 : 10),
        version: kHelperVersion,
        message: trusted ? "AX 辅助功能已授权" : "缺少 macOS 辅助功能权限，请在系统设置开启",
        app_installed: appURL != nil,
        app_path: appURL?.path,
        app_running: runningApp != nil,
        app_auto_launched: autoLaunched,
        ax_trusted: trusted,
        window_count: winCount,
        current_model: curModel.isEmpty ? nil : curModel,
        menu_capabilities: caps,
        canvas_identifiers_ready: true
    ))
}

guard AXIsProcessTrusted() else {
    emitAndExit(HelperOutput(ok: false, code: 10, error: "缺少 macOS 辅助功能授权（AXIsProcessTrusted=false）", ax_trusted: false))
}

let autoLaunchEnabled = !hasFlag("--no-auto-launch")
let runRes = ensureGeminiRunning(autoLaunch: autoLaunchEnabled)
guard let app = runRes.app else {
    emitAndExit(HelperOutput(
        ok: false,
        code: 11,
        error: runRes.error ?? "Gemini.app 当前未运行，请先打开并登录 Gemini.app",
        app_running: false,
        app_auto_launched: runRes.launched
    ))
}

let axApp = AXUIElementCreateApplication(app.processIdentifier)

if cmd == "ensure-worker-window" {
    _ = hasFlag("--new")
    let uiLockFd = acquireUiDispatchLock()
    let res = ensurePrimaryMainWindow(axApp)
    let winCount = getStandardWindows(axApp).count
    let winTitle = res.window.map { axString($0, kAXTitleAttribute) }
    releaseUiDispatchLock(uiLockFd)
    guard res.window != nil else {
        emitAndExit(HelperOutput(ok: false, code: 12, error: res.error ?? "定位主工作窗口失败", app_auto_launched: runRes.launched))
    }
    emitAndExit(HelperOutput(
        ok: true,
        code: 0,
        message: "已定位并复用 Gemini.app 唯一主窗口（不新建弹窗）",
        app_auto_launched: runRes.launched,
        window_count: winCount,
        worker_window_title: winTitle
    ))
}

if cmd == "run-temp-chat" {
    guard let pfile = argValue("--prompt-file"),
          let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
          !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "run-temp-chat 需要有效的 --prompt-file"))
    }
    let timeoutSec = Double(argValue("--timeout-sec") ?? "300") ?? 300.0
    let modelCandidates = (argValue("--model") ?? "")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    let closeWin = hasFlag("--close-window")
    let useStandardChat = hasFlag("--standard-chat") || (argValue("--session-mode")?.lowercased() == "standard")
    let deleteChatAfter = hasFlag("--delete-chat")
    let activeSessionMode = useStandardChat ? "standard" : "temporary"

    let initialFrontApp = NSWorkspace.shared.frontmostApplication
    // 单主窗口全程持有 ax_ui.lock 串行排队，彻底杜绝多路并发冲撞与新建小窗口抢占桌面
    var uiLockFd = acquireUiDispatchLock()
    let winRes = ensurePrimaryMainWindow(axApp)
    guard let win = winRes.window else {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位 Gemini.app 主窗口"))
    }

    var startModelToRestore = ""
    var modelRestored = false
    var beforeConvIds: Set<String> = []
    var createdConvId: String? = nil

    func captureCreatedConvIdIfNeeded() {
        guard useStandardChat && deleteChatAfter && createdConvId == nil else { return }
        let nowIds = listSidebarConvIds(win)
        if let diff = nowIds.first(where: { !beforeConvIds.contains($0) }) {
            createdConvId = diff
        }
    }

    func cleanupAndEmit(_ outIn: HelperOutput) -> Never {
        var out = outIn
        out.session_mode = activeSessionMode
        var tempRestoreLockFd: Int32 = -1
        if uiLockFd < 0 {
            tempRestoreLockFd = acquireUiDispatchLock()
        }
        if !modelRestored && !startModelToRestore.isEmpty {
            restoreModelIfChanged(axApp, win, originalModel: startModelToRestore)
            modelRestored = true
        }
        if useStandardChat && deleteChatAfter {
            captureCreatedConvIdIfNeeded()
        }
        if closeWin && out.ok && (countCopyButtons(win) > 0 || (useStandardChat && deleteChatAfter)) {
            // 常规收尾清空刚跑完的对话画面，让主窗口回到干净新对话页且绝不关闭主窗口
            pressWindowNewChatButton(axApp, win)
        }
        if useStandardChat && deleteChatAfter {
            if let cid = createdConvId {
                out.conv_id = cid
                out.chat_deleted = deleteSidebarConversation(axApp, win, convId: cid)
            } else {
                out.chat_deleted = false
            }
        }
        if let prev = initialFrontApp,
           prev.bundleIdentifier != kGeminiBundleID,
           NSWorkspace.shared.frontmostApplication?.bundleIdentifier == kGeminiBundleID {
            let prevAx = AXUIElementCreateApplication(prev.processIdentifier)
            _ = AXUIElementSetAttributeValue(prevAx, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
            _ = prev.activate(options: [])
            usleep(80_000)
        }
        if tempRestoreLockFd >= 0 {
            releaseUiDispatchLock(tempRestoreLockFd)
        }
        if uiLockFd >= 0 {
            releaseUiDispatchLock(uiLockFd)
            uiLockFd = -1
        }
        emitAndExit(out)
    }

    if useStandardChat {
        if deleteChatAfter {
            _ = ensureSidebarOpen(win)
            beforeConvIds = Set(listSidebarConvIds(win))
        }
        _ = activateFreshStandardChat(axApp, win)
    } else {
        _ = activateFreshTemporaryChat(axApp, win)
    }

    let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: false)
    startModelToRestore = modelSel.startModel
    let beforeCopyCount = countCopyButtons(win)
    let beforeTexts: [String] = {
        var t: [String] = []
        collectContentTexts(findContentContainer(win), out: &t)
        return t
    }()

    let sendRes = writeAndSendPrompt(win, prompt: prompt)

    if !sendRes.ok {
        cleanupAndEmit(HelperOutput(
            ok: false,
            code: 14,
            error: sendRes.error,
            model_actual: modelSel.actual,
            model_changed: modelSel.changed,
            maybe_sent: sendRes.maybeSent
        ))
    }

    let promptTrimmed = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
    let beforeSet = Set(beforeTexts)
    func filterAssistantDelta(_ texts: [String]) -> [String] {
        let curWinTitle = axString(win, kAXTitleAttribute)
        return texts.compactMap { raw -> String? in
            let t = raw.replacingOccurrences(of: "\u{FFFC}", with: "").trimmingCharacters(in: .whitespacesAndNewlines)
            if t.isEmpty || beforeSet.contains(raw) || beforeSet.contains(t) { return nil }
            if isUiChromeNoise(t, winTitle: curWinTitle) { return nil }
            if t == promptTrimmed { return nil }
            return t
        }
    }

    var sawRunning = waitUntil(timeoutSec: 10.0, intervalMs: 120) {
        findStopButton(win) != nil || countCopyButtons(win) > beforeCopyCount
    }

    let deadline = CFAbsoluteTimeGetCurrent() + timeoutSec
    var lastAnswerJoined = ""
    var stableTicks = 0
    var fallbackStableTicks = 0
    var finished = false

    while CFAbsoluteTimeGetCurrent() < deadline {
        captureCreatedConvIdIfNeeded()
        let isRunning = (findStopButton(win) != nil)
        if isRunning { sawRunning = true }

        var curTexts: [String] = []
        collectContentTexts(findContentContainer(win), out: &curTexts)
        let answerDelta = filterAssistantDelta(curTexts)
        let flags = detectRateLimitOrQuotaFromNodes(answerDelta)
        if !isRunning && (flags.rateLimited || flags.quotaExhausted) {
            cleanupAndEmit(HelperOutput(
                ok: false,
                code: 19,
                error: flags.quotaExhausted ? "Gemini App 用量限额已达上限" : "触发短时间限流（Too many requests）",
                model_actual: modelSel.actual,
                rate_limited: flags.rateLimited,
                quota_exhausted: flags.quotaExhausted
            ))
        }
        if !isRunning {
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                cleanupAndEmit(HelperOutput(
                    ok: false,
                    code: 18,
                    error: "Gemini.app 服务端回合错误: \(failedTurn.message ?? "未知错误")",
                    model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual
                ))
            }
        }

        let hasCompletedAnchor = countCopyButtons(win) > beforeCopyCount
        let answerJoined = answerDelta.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if !isRunning && !answerJoined.isEmpty && hasCompletedAnchor {
            if answerJoined == lastAnswerJoined {
                stableTicks += 1
                if stableTicks >= 2 {
                    finished = true
                    break
                }
            } else {
                lastAnswerJoined = answerJoined
                stableTicks = 0
            }
        } else if !isRunning && !answerJoined.isEmpty && sawRunning {
            // 无 copy-button 的特殊系统卡片回退稳态（必须先见过运行态且连续稳定 3.2s）
            if answerJoined == lastAnswerJoined {
                fallbackStableTicks += 1
                if fallbackStableTicks >= 8 {
                    finished = true
                    break
                }
            } else {
                lastAnswerJoined = answerJoined
                fallbackStableTicks = 0
            }
        } else {
            stableTicks = 0
            fallbackStableTicks = 0
        }
        usleep(400_000)
    }

    var finalTexts: [String] = []
    collectContentTexts(findContentContainer(win), out: &finalTexts)
    let answer = filterAssistantDelta(finalTexts).joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)

    if !finished {
        cleanupAndEmit(HelperOutput(
            ok: false,
            code: 124,
            error: "临时对话子代理等待回答超时",
            model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
            body_text: answer.isEmpty ? nil : answer
        ))
    }
    cleanupAndEmit(HelperOutput(
        ok: true,
        code: 0,
        message: "临时对话子代理完成",
        app_auto_launched: runRes.launched,
        model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
        model_changed: modelSel.changed,
        available_models: modelSel.seen,
        response: answer,
        backup_skipped: sendRes.backupSkipped
    ))
}

if cmd == "run-deep-research" {
    let phase = (argValue("--phase") ?? "auto").lowercased()
    guard phase == "plan" || phase == "confirm" || phase == "auto" else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "run-deep-research --phase 仅支持 plan | confirm | auto"))
    }
    let timeoutSec = Double(argValue("--timeout-sec") ?? "900") ?? 900.0
    _ = hasFlag("--close-window")
    let modelCandidates = (argValue("--model") ?? "Carbon High,Carbon 高,Neon High,Neon 高")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }

    var uiLockFd = acquireUiDispatchLock()
    let winRes = ensurePrimaryMainWindow(axApp)
    guard let win = winRes.window else {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位 Deep Research 主窗口", app_auto_launched: runRes.launched))
    }

    var startModelToRestore = ""
    var modelRestored = false
    func finishDr(_ out: HelperOutput, keepWindowForConfirm: Bool = false) -> Never {
        var tempRestoreLockFd: Int32 = -1
        if uiLockFd < 0 {
            tempRestoreLockFd = acquireUiDispatchLock()
        }
        if !keepWindowForConfirm && !modelRestored && !startModelToRestore.isEmpty {
            restoreModelIfChanged(axApp, win, originalModel: startModelToRestore)
            modelRestored = true
        }
        if tempRestoreLockFd >= 0 {
            releaseUiDispatchLock(tempRestoreLockFd)
        }
        if uiLockFd >= 0 {
            releaseUiDispatchLock(uiLockFd)
            uiLockFd = -1
        }
        emitAndExit(out)
    }

    let drStartTime = CFAbsoluteTimeGetCurrent()
    let rawPlanWaitSec = min(max(300.0, timeoutSec * 0.6), max(180.0, timeoutSec))
    let planWaitSec = min(rawPlanWaitSec, timeoutSec)

    var trackedConvId = argValue("--conv-id")
    var capturedPlan = ""
    var actualModel = ""
    var modelChanged = false

    if phase == "plan" || phase == "auto" {
        guard let pfile = argValue("--prompt-file"),
              let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
              !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            finishDr(HelperOutput(ok: false, code: 2, error: "run-deep-research (\(phase)) 需要有效的 --prompt-file"))
        }

        _ = ensureSidebarOpen(win)
        let beforeIds = Set(listSidebarConvIds(win))

        pressWindowNewChatButton(axApp, win)
        if let askBtn = axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-ask" }) {
            _ = axPress(askBtn)
            usleep(250_000)
        } else {
            setAppMainWindowQuietly(win)
            if let swChat = findMenuItem(axApp, titles: ["切换到对话", "Switch to Chat"]) {
                _ = axPress(swChat)
                usleep(250_000)
            }
        }

        let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: false)
        startModelToRestore = modelSel.startModel
        actualModel = modelSel.actual
        modelChanged = modelSel.changed

        let drActivated = activateDeepResearchTool(axApp, win)
        if !drActivated {
            finishDr(HelperOutput(
                ok: false,
                code: 15,
                error: "未能激活 Gemini.app Deep Research 工具芯片，请确认账号已开通 Deep Research",
                app_auto_launched: runRes.launched,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                model_changed: modelChanged
            ))
        }

        let sendRes = writeAndSendPrompt(win, prompt: prompt)
        if !sendRes.ok {
            finishDr(HelperOutput(
                ok: false,
                code: 14,
                error: sendRes.error,
                app_auto_launched: runRes.launched,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                model_changed: modelChanged,
                maybe_sent: sendRes.maybeSent
            ))
        }

        _ = waitUntil(timeoutSec: 6.0, intervalMs: 200) {
            let nowIds = listSidebarConvIds(win)
            if let diff = nowIds.first(where: { !beforeIds.contains($0) }) {
                trackedConvId = diff
                return true
            }
            return false
        }

        let planStartTime = CFAbsoluteTimeGetCurrent()
        var planReady = false
        var planRateFlags: (rateLimited: Bool, quotaExhausted: Bool) = (false, false)
        var planFailedErrMsg: String? = nil

        while true {
            if findStartResearchButton(win) != nil {
                planReady = true
                break
            }
            let failedErr = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedErr.present {
                planFailedErrMsg = failedErr.message ?? "Gemini.app Deep Research 返回服务端回合错误卡片"
                break
            }
            let nodes = collectNonSidebarContentTexts(win, maxDepth: 28)
            let flags = detectRateLimitOrQuotaFromNodes(Array(nodes.suffix(4)))
            if flags.rateLimited || flags.quotaExhausted {
                planRateFlags = flags
                break
            }

            let now = CFAbsoluteTimeGetCurrent()
            let planElapsed = now - planStartTime
            let totalElapsed = now - drStartTime
            if planElapsed >= planWaitSec {
                // 仍在活跃思考（stop_button 未消失）且总耗时未超 timeoutSec * 0.85 时继续延展等待
                if findStopButton(win) == nil || totalElapsed >= timeoutSec * 0.85 {
                    break
                }
            }
            if totalElapsed >= timeoutSec {
                break
            }
            usleep(400_000)
        }

        if !planReady && planFailedErrMsg == nil && !planRateFlags.rateLimited && !planRateFlags.quotaExhausted {
            let graceSec = min(2.0, max(0.0, timeoutSec - (CFAbsoluteTimeGetCurrent() - drStartTime)))
            if graceSec > 0 && waitUntil(timeoutSec: graceSec, intervalMs: 200, cond: { findStartResearchButton(win) != nil }) {
                planReady = true
            }
        }

        if let errMsg = planFailedErrMsg {
            finishDr(HelperOutput(
                ok: false,
                code: 18,
                error: errMsg,
                app_auto_launched: runRes.launched,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId
            ))
        }

        let postPlanNodes = collectNonSidebarContentTexts(win, maxDepth: 28)
        let postFlags = detectRateLimitOrQuotaFromNodes(Array(postPlanNodes.suffix(4)))
        let finalRateLimited = planRateFlags.rateLimited || postFlags.rateLimited
        let finalQuotaExhausted = planRateFlags.quotaExhausted || postFlags.quotaExhausted
        if finalRateLimited || finalQuotaExhausted {
            finishDr(HelperOutput(
                ok: false,
                code: 19,
                error: finalQuotaExhausted ? "Deep Research 配额已达上限" : "Deep Research 触发限流",
                app_auto_launched: runRes.launched,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                rate_limited: finalRateLimited,
                quota_exhausted: finalQuotaExhausted,
                conv_id: trackedConvId
            ))
        }

        capturedPlan = extractDeepResearchPlanText(win)
        if !planReady || findStartResearchButton(win) == nil {
            let lateFailed = inspectFailedTurnError(win, dismissIfPresent: false)
            if lateFailed.present {
                finishDr(HelperOutput(
                    ok: false,
                    code: 18,
                    error: lateFailed.message ?? "Gemini.app Deep Research 返回服务端回合错误卡片",
                    app_auto_launched: runRes.launched,
                    model_actual: actualModel.isEmpty ? nil : actualModel,
                    research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                    conv_id: trackedConvId
                ))
            }
            finishDr(HelperOutput(
                ok: false,
                code: 16,
                error: "等待 Deep Research 研究计划卡片超时",
                app_auto_launched: runRes.launched,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                ready_to_start: false,
                conv_id: trackedConvId
            ))
        }

        if phase == "plan" {
            finishDr(HelperOutput(
                ok: true,
                code: 0,
                message: "Deep Research 研究计划已就绪，等待确认开跑",
                app_auto_launched: runRes.launched,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                model_changed: modelChanged,
                research_plan: capturedPlan,
                ready_to_start: true,
                conv_id: trackedConvId
            ), keepWindowForConfirm: true)
        }
    } else {
        if let cid = trackedConvId, !cid.isEmpty {
            if ensureSidebarOpen(win), let slot = findSidebarConv(win, convId: cid) {
                _ = axPress(slot.el)
                usleep(350_000)
                _ = waitUntil(timeoutSec: 3.0, intervalMs: 150) {
                    findStartResearchButton(win) != nil ||
                        findEditPlanButton(win) != nil ||
                        isDeepResearchStillRunning(win) ||
                        hasCanvasEntryChip(win)
                }
            }
        }
        actualModel = readModelName(win)
    }

    // 若提供 --edit-prompt-file，先点击修改计划发送修订指令，等待旧按钮消失或正文变化后再等待新按钮就绪
    if let editFile = argValue("--edit-prompt-file") {
        guard let editPrompt = try? String(contentsOfFile: editFile, encoding: .utf8),
              !editPrompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            finishDr(HelperOutput(ok: false, code: 2, error: "run-deep-research --edit-prompt-file 无法读取或为空", conv_id: trackedConvId))
        }
        guard let editBtn = findEditPlanButton(win) else {
            finishDr(HelperOutput(ok: false, code: 16, error: "未找到 Deep Research 修改计划按钮（tab_stop_修改计划 / Edit plan）", conv_id: trackedConvId))
        }

        let preEditJoined = collectNonSidebarContentTexts(win, maxDepth: 28).joined(separator: "\n")

        setAppMainWindowQuietly(win)
        _ = axPress(editBtn)
        usleep(350_000)
        let editSend = writeAndSendPrompt(win, prompt: editPrompt)
        if !editSend.ok {
            finishDr(HelperOutput(
                ok: false,
                code: 14,
                error: editSend.error ?? "发送 Deep Research 计划修改指令失败",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId,
                maybe_sent: editSend.maybeSent
            ))
        }

        var sawOldButtonGoneOrBusy = false
        _ = waitUntil(timeoutSec: 15.0, intervalMs: 300) {
            if findStartResearchButton(win) == nil || isDeepResearchStillRunning(win) {
                sawOldButtonGoneOrBusy = true
                return true
            }
            let curJoined = collectNonSidebarContentTexts(win, maxDepth: 28).joined(separator: "\n")
            return curJoined != preEditJoined
        }

        let editStartTime = CFAbsoluteTimeGetCurrent()
        var editRateFlags: (rateLimited: Bool, quotaExhausted: Bool) = (false, false)
        var editFailedErrMsg: String? = nil
        var revisedReady = false

        while true {
            let failedErr = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedErr.present {
                editFailedErrMsg = failedErr.message ?? "Gemini.app Deep Research 计划修订返回服务端回合错误卡片"
                break
            }
            let curTexts = collectNonSidebarContentTexts(win, maxDepth: 28)
            let curJoined = curTexts.joined(separator: "\n")
            let busy = isDeepResearchStillRunning(win)
            if !busy {
                let flags = detectRateLimitOrQuotaFromNodes(Array(curTexts.suffix(4)))
                if flags.rateLimited || flags.quotaExhausted {
                    editRateFlags = flags
                    break
                }
            } else {
                sawOldButtonGoneOrBusy = true
            }
            if !busy && findStartResearchButton(win) != nil && (sawOldButtonGoneOrBusy || curJoined != preEditJoined) {
                revisedReady = true
                break
            }

            let now = CFAbsoluteTimeGetCurrent()
            let editElapsed = now - editStartTime
            let totalElapsed = now - drStartTime
            if editElapsed >= planWaitSec {
                if findStopButton(win) == nil || totalElapsed >= timeoutSec * 0.85 {
                    break
                }
            }
            if totalElapsed >= timeoutSec {
                break
            }
            usleep(400_000)
        }

        if let errMsg = editFailedErrMsg {
            finishDr(HelperOutput(
                ok: false,
                code: 18,
                error: errMsg,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId
            ))
        }
        if editRateFlags.rateLimited || editRateFlags.quotaExhausted {
            finishDr(HelperOutput(
                ok: false,
                code: 19,
                error: editRateFlags.quotaExhausted ? "Deep Research 配额已达上限" : "Deep Research 触发限流",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                rate_limited: editRateFlags.rateLimited,
                quota_exhausted: editRateFlags.quotaExhausted,
                conv_id: trackedConvId
            ))
        }
        if !revisedReady {
            finishDr(HelperOutput(
                ok: false,
                code: 16,
                error: "等待修订后的 Deep Research 研究计划就绪超时",
                model_actual: actualModel.isEmpty ? nil : actualModel,
                conv_id: trackedConvId
            ))
        }

        capturedPlan = extractDeepResearchPlanText(win)
    }

    var preStartSet: Set<String> = []
    var startTriggerMethod = "already_running"

    if findStartResearchButton(win) != nil {
        let preStartTexts = collectNonSidebarContentTexts(win, maxDepth: 28)
        preStartSet = Set(preStartTexts.map { cleanAxText($0) }.filter { !$0.isEmpty })

        let triggerRes = triggerStartResearchWithVerification(axApp, win)
        if !triggerRes.ok {
            finishDr(HelperOutput(
                ok: false,
                code: 16,
                error: triggerRes.error ?? "已定位 Deep Research 开始研究按钮但三次触发均未生效",
                app_auto_launched: runRes.launched,
                model_actual: actualModel.isEmpty ? nil : actualModel,
                research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                conv_id: trackedConvId
            ))
        }
        startTriggerMethod = triggerRes.method
        usleep(300_000)
    } else if phase == "confirm" && (isDeepResearchStillRunning(win) || hasCanvasEntryChip(win)) {
        // phase == "confirm" 优雅衔接：研究已在运行或已生成 Canvas 芯片，跳过点击直接进入完成等待循环（不快照 preStartSet 以免截断流式正文）
    } else {
        finishDr(HelperOutput(
            ok: false,
            code: 16,
            error: "未找到 Deep Research 开始研究按钮（tab_stop_开始研究 / Start research）",
            model_actual: actualModel.isEmpty ? nil : actualModel,
            conv_id: trackedConvId
        ))
    }

    // 单主窗口全程持锁等待 Deep Research 完成（Canvas 与无 Canvas 新增正文双稳态收敛 + 服务端错误/限流早退）
    let deadline = drStartTime + timeoutSec
    var canvasReadyTicks = 0
    var textStableTicks = 0
    var lastDeltaJoined = ""
    var finished = false
    while CFAbsoluteTimeGetCurrent() < deadline {
        let busy = isDeepResearchStillRunning(win)
        let hasCanvas = hasCanvasEntryChip(win)

        let curTexts = collectNonSidebarContentTexts(win, maxDepth: 28)
        let deltaNodes = curTexts
            .map { cleanAxText($0) }
            .filter { !$0.isEmpty && !preStartSet.contains($0) }

        if !busy {
            let failedErr = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedErr.present {
                finishDr(HelperOutput(
                    ok: false,
                    code: 18,
                    error: failedErr.message ?? "Gemini.app Deep Research 返回服务端回合错误卡片",
                    app_auto_launched: runRes.launched,
                    model_actual: actualModel.isEmpty ? nil : actualModel,
                    research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                    conv_id: trackedConvId
                ))
            }
            let flags = detectRateLimitOrQuotaFromNodes(Array(deltaNodes.suffix(4)))
            if flags.rateLimited || flags.quotaExhausted {
                finishDr(HelperOutput(
                    ok: false,
                    code: 19,
                    error: flags.quotaExhausted ? "Deep Research 配额已达上限" : "Deep Research 触发限流",
                    app_auto_launched: runRes.launched,
                    model_actual: actualModel.isEmpty ? nil : actualModel,
                    research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
                    rate_limited: flags.rateLimited,
                    quota_exhausted: flags.quotaExhausted,
                    conv_id: trackedConvId
                ))
            }
        }

        if !busy && hasCanvas {
            canvasReadyTicks += 1
            textStableTicks = 0
            if canvasReadyTicks >= 3 {
                finished = true
                break
            }
        } else if !busy && !hasCanvas {
            canvasReadyTicks = 0
            let deltaJoined = deltaNodes.joined(separator: "\n")
            if deltaJoined.count >= 80 {
                if deltaJoined == lastDeltaJoined {
                    textStableTicks += 1
                    if textStableTicks >= 4 {
                        finished = true
                        break
                    }
                } else {
                    lastDeltaJoined = deltaJoined
                    textStableTicks = 0
                }
            } else {
                textStableTicks = 0
            }
        } else {
            canvasReadyTicks = 0
            textStableTicks = 0
        }
        usleep(1_000_000)
    }

    let canvasRes = extractCanvasContent(win, preferCode: false)
    let bodyTexts = collectNonSidebarContentTexts(win, maxDepth: 32)
    let deltaFallback = bodyTexts
        .map { cleanAxText($0) }
        .filter { !$0.isEmpty && !preStartSet.contains($0) }
        .joined(separator: "\n")
    let finalReport = (canvasRes.content?.isEmpty == false) ? canvasRes.content! : deltaFallback

    if !finished {
        finishDr(HelperOutput(
            ok: false,
            code: 124,
            error: "Deep Research 等待完成超时",
            app_auto_launched: runRes.launched,
            model_actual: actualModel.isEmpty ? nil : actualModel,
            research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
            conv_id: trackedConvId,
            body_text: finalReport.isEmpty ? nil : finalReport
        ))
    }

    finishDr(HelperOutput(
        ok: true,
        code: 0,
        message: "Deep Research 完成并已提取报告（trigger=\(startTriggerMethod)）",
        app_auto_launched: runRes.launched,
        model_actual: actualModel.isEmpty ? nil : actualModel,
        model_changed: modelChanged,
        response: finalReport,
        research_plan: capturedPlan.isEmpty ? nil : capturedPlan,
        canvas_content: canvasRes.content,
        canvas_mode: canvasRes.mode,
        conv_id: trackedConvId
    ))
}

if cmd == "run-canvas" {
    guard let pfile = argValue("--prompt-file"),
          let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
          !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "run-canvas 需要有效的 --prompt-file"))
    }
    let timeoutSec = Double(argValue("--timeout-sec") ?? "300") ?? 300.0
    let preferCode = !hasFlag("--no-prefer-code")
    _ = hasFlag("--close-window")
    let modelCandidates = (argValue("--model") ?? "Carbon High,Carbon 高,Neon High,Neon 高")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }

    var uiLockFd = acquireUiDispatchLock()
    let winRes = ensurePrimaryMainWindow(axApp)
    guard let win = winRes.window else {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位 Canvas 主窗口", app_auto_launched: runRes.launched))
    }

    var startModelToRestore = ""
    var modelRestored = false
    func finishCanvas(_ out: HelperOutput) -> Never {
        var tempRestoreLockFd: Int32 = -1
        if uiLockFd < 0 {
            tempRestoreLockFd = acquireUiDispatchLock()
        }
        if !modelRestored && !startModelToRestore.isEmpty {
            restoreModelIfChanged(axApp, win, originalModel: startModelToRestore)
            modelRestored = true
        }
        if tempRestoreLockFd >= 0 {
            releaseUiDispatchLock(tempRestoreLockFd)
        }
        if uiLockFd >= 0 {
            releaseUiDispatchLock(uiLockFd)
            uiLockFd = -1
        }
        emitAndExit(out)
    }

    pressWindowNewChatButton(axApp, win)
    let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: false)
    startModelToRestore = modelSel.startModel

    let beforeCopyCount = countCopyButtons(win)
    var beforeTexts: [String] = []
    collectContentTexts(findContentContainer(win), out: &beforeTexts)
    let beforeSet = Set(beforeTexts)

    let sendRes = writeAndSendPrompt(win, prompt: prompt)

    if !sendRes.ok {
        finishCanvas(HelperOutput(
            ok: false,
            code: 14,
            error: sendRes.error,
            app_auto_launched: runRes.launched,
            model_actual: modelSel.actual,
            model_changed: modelSel.changed,
            maybe_sent: sendRes.maybeSent
        ))
    }

    let promptTrimmed = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
    func filterCanvasAssistantDelta(_ texts: [String]) -> [String] {
        let curWinTitle = axString(win, kAXTitleAttribute)
        return texts.filter { raw in
            let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if t.isEmpty || beforeSet.contains(raw) || beforeSet.contains(t) { return false }
            if isUiChromeNoise(t, winTitle: curWinTitle) { return false }
            if t == promptTrimmed { return false }
            return true
        }
    }

    var sawRunning = waitUntil(timeoutSec: 10.0, intervalMs: 120) {
        findStopButton(win) != nil || countCopyButtons(win) > beforeCopyCount
    }
    let deadline = CFAbsoluteTimeGetCurrent() + timeoutSec
    var stableTicks = 0
    var lastStateKey = ""
    var finished = false
    while CFAbsoluteTimeGetCurrent() < deadline {
        let isRunning = (findStopButton(win) != nil)
        if isRunning { sawRunning = true }

        var texts: [String] = []
        collectContentTexts(findContentContainer(win), out: &texts)
        let answerDelta = filterCanvasAssistantDelta(texts)
        let flags = detectRateLimitOrQuotaFromNodes(answerDelta)
        if !isRunning && (flags.rateLimited || flags.quotaExhausted) {
            finishCanvas(HelperOutput(
                ok: false,
                code: 19,
                error: flags.quotaExhausted ? "Gemini App Canvas 用量限额已达上限" : "Gemini App Canvas 触发短时间限流",
                app_auto_launched: runRes.launched,
                model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
                rate_limited: flags.rateLimited,
                quota_exhausted: flags.quotaExhausted
            ))
        }
        if !isRunning {
            let failedTurn = inspectFailedTurnError(win, dismissIfPresent: false)
            if failedTurn.present {
                finishCanvas(HelperOutput(
                    ok: false,
                    code: 18,
                    error: "Gemini.app 服务端回合错误: \(failedTurn.message ?? "未知错误")",
                    app_auto_launched: runRes.launched,
                    model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual
                ))
            }
        }

        let hasCanvasChip = axFind(win, maxDepth: 18, pred: { el in
            let id = axString(el, "AXIdentifier")
            return id == "canvas-entry-chip" || id == "canvas-open-button" || id == "canvas-panel-title"
        }) != nil
        let hasCompletedAnchor = countCopyButtons(win) > beforeCopyCount
        let answerJoined = answerDelta.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if !isRunning && (hasCanvasChip || (hasCompletedAnchor && !answerJoined.isEmpty)) {
            let stateKey = "\(hasCanvasChip ? "1" : "0")|\(answerJoined)"
            if stateKey == lastStateKey {
                stableTicks += 1
                if stableTicks >= 2 {
                    finished = true
                    break
                }
            } else {
                lastStateKey = stateKey
                stableTicks = 0
            }
        } else if !isRunning && !answerJoined.isEmpty && sawRunning {
            let stateKey = "fallback|\(answerJoined)"
            if stateKey == lastStateKey {
                stableTicks += 1
                if stableTicks >= 8 {
                    finished = true
                    break
                }
            } else {
                lastStateKey = stateKey
                stableTicks = 0
            }
        } else {
            stableTicks = 0
        }
        usleep(400_000)
    }

    let canvasRes = extractCanvasContent(win, preferCode: preferCode)
    var chatTexts: [String] = []
    collectContentTexts(findContentContainer(win), out: &chatTexts)
    let chatJoined = filterCanvasAssistantDelta(chatTexts).joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)

    let finalOut = (canvasRes.content?.isEmpty == false) ? canvasRes.content! : chatJoined
    if !finished {
        finishCanvas(HelperOutput(
            ok: false,
            code: 124,
            error: "Canvas 等待回答完成超时",
            app_auto_launched: runRes.launched,
            model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
            body_text: finalOut.isEmpty ? nil : finalOut
        ))
    }

    finishCanvas(HelperOutput(
        ok: !finalOut.isEmpty,
        code: finalOut.isEmpty ? 124 : 0,
        message: canvasRes.content != nil ? "已提取 Canvas 源码/内容" : "未检测到独立 Canvas，已回退提取聊天区内容",
        app_auto_launched: runRes.launched,
        model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
        model_changed: modelSel.changed,
        response: finalOut,
        canvas_content: canvasRes.content,
        canvas_mode: canvasRes.mode ?? "chat_fallback",
        backup_skipped: sendRes.backupSkipped
    ))
}

if cmd == "dispatch-task-slot" {
    guard let convId = argValue("--conv-id"), !convId.isEmpty,
          let pfile = argValue("--prompt-file"),
          let prompt = try? String(contentsOfFile: pfile, encoding: .utf8),
          !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "dispatch-task-slot 需要 --conv-id 与 --prompt-file"))
    }
    let modelCandidates = (argValue("--model") ?? "")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    let mountDir = (argValue("--mount-dir") ?? argValue("--dir") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)

    let uiLockFd = acquireUiDispatchLock()
    func unlockAndEmit(_ out: HelperOutput) -> Never {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(out)
    }

    let winRes = ensureSidebarWindow(axApp)
    guard let win = winRes.window else {
        unlockAndEmit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位带侧边栏的任务工作窗口"))
    }
    guard ensureSidebarOpen(win), let slot = findSidebarConv(win, convId: convId) else {
        unlockAndEmit(HelperOutput(ok: false, code: 13, error: "侧边栏未找到预建任务槽位: \(convId)", conv_id: convId, conv_found: false))
    }
    let st = sidebarFlags(slot.desc)
    if st.inProgress {
        unlockAndEmit(HelperOutput(ok: false, code: 13, error: "任务槽位 \(convId) 正处于运行中", conv_id: convId, in_progress: true, needs_attention: st.needsAttention))
    }

    _ = axPress(slot.el)
    _ = waitUntil(timeoutSec: 3.0, intervalMs: 80) {
        findComposerTextArea(win) != nil || inspectFailedTurnError(win, dismissIfPresent: false).present
    }
    usleep(200_000)

    if st.needsAttention || inspectFailedTurnError(win, dismissIfPresent: false).present {
        // 强制先检查是否存在真实工具/高危安全确认卡，绝不误清待人工确认的安全卡片
        let card = inspectConfirmationCard(
            win,
            approveIfVerified: false,
            expectedCardSha256: nil,
            sidebarNeedsAttention: st.needsAttention
        )
        if let cardTitle = card.title {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: "任务槽位 \(convId) 存在待确认安全卡片: \(cardTitle)",
                conv_id: convId,
                in_progress: false,
                needs_attention: true,
                confirmation_title: cardTitle,
                confirmation_body: card.body,
                confirmation_sha256: card.sha256,
                confirmation_truncated: card.truncated ? true : nil,
                card_category: card.category
            ))
        }
        let failedTurn = inspectFailedTurnError(win, dismissIfPresent: true)
        if failedTurn.present {
            if !failedTurn.dismissed {
                unlockAndEmit(HelperOutput(
                    ok: false,
                    code: 13,
                    error: "任务槽位 \(convId) 遗留服务端错误卡片且未能自动返回清除: \(failedTurn.message ?? "未知错误")",
                    conv_id: convId,
                    in_progress: false,
                    needs_attention: true
                ))
            }
            _ = waitUntil(timeoutSec: 2.5, intervalMs: 80) { findComposerTextArea(win) != nil }
            usleep(150_000)
        } else if st.needsAttention && findComposerTextArea(win) == nil {
            unlockAndEmit(HelperOutput(ok: false, code: 13, error: "任务槽位 \(convId) 正处于待确认态且输入框不可用", conv_id: convId, in_progress: false, needs_attention: true))
        }
    }

    if findStopButton(win) != nil {
        unlockAndEmit(HelperOutput(ok: false, code: 13, error: "任务槽位正文仍有运行中 stop_button", conv_id: convId, in_progress: true))
    }

    guard ensureTaskModeActive(axApp, win) else {
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 13,
            error: "任务槽位 \(convId) 未处于任务模式且无法切换到任务模式",
            conv_id: convId
        ))
    }

    var boundFolder: String? = nil
    if !mountDir.isEmpty {
        let bindRes = bindTaskFolderInComposer(axApp, win, mountDir: mountDir)
        if !bindRes.ok {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: bindRes.error ?? "任务槽位绑定文件夹失败",
                conv_id: convId,
                folder_bind_failed: true
            ))
        }
        boundFolder = bindRes.boundPath
    }

    let baselineLastText = extractLatestAssistantTurnText(win)

    let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: true)
    if !modelCandidates.isEmpty && !modelSel.ok {
        restoreModelIfChanged(axApp, win, originalModel: modelSel.startModel)
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 15,
            error: "任务模式切模失败：未能匹配目标候选模型 [\(modelCandidates.joined(separator: ", "))]",
            app_auto_launched: runRes.launched,
            model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
            available_models: modelSel.seen.isEmpty ? nil : modelSel.seen,
            conv_id: convId,
            bound_folder: boundFolder
        ))
    }

    let sendRes = writeAndSendPrompt(win, prompt: prompt)
    if !sendRes.ok {
        restoreModelIfChanged(axApp, win, originalModel: modelSel.startModel)
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 14,
            error: sendRes.error,
            app_auto_launched: runRes.launched,
            model_actual: modelSel.actual,
            conv_id: convId,
            maybe_sent: sendRes.maybeSent,
            bound_folder: boundFolder
        ))
    }

    unlockAndEmit(HelperOutput(
        ok: true,
        code: 0,
        message: "已后台零弹窗派发至任务槽位",
        app_auto_launched: runRes.launched,
        model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
        model_changed: modelSel.changed,
        conv_id: convId,
        last_assistant_text: baselineLastText,
        backup_skipped: sendRes.backupSkipped,
        bound_folder: boundFolder
    ))
}

if cmd == "poll-task-slot" {
    guard let convId = argValue("--conv-id"), !convId.isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "poll-task-slot 需要 --conv-id"))
    }
    let approveVerified = hasFlag("--approve-verified-card")
    let preferAlwaysAllow = hasFlag("--prefer-always-allow")
    let denyCard = hasFlag("--deny-card")
    if approveVerified && denyCard {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "poll-task-slot 不能同时指定 --approve-verified-card 与 --deny-card"))
    }
    let expectedCardSha = argValue("--expected-card-sha256")
    let uiLockFd = acquireUiDispatchLock()
    func unlockAndEmit(_ out: HelperOutput) -> Never {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(out)
    }

    let winRes = ensureSidebarWindow(axApp)
    guard let win = winRes.window else {
        unlockAndEmit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位带侧边栏的任务工作窗口"))
    }
    guard ensureSidebarOpen(win), let slot = findSidebarConv(win, convId: convId) else {
        unlockAndEmit(HelperOutput(ok: true, code: 0, conv_id: convId, conv_found: false, in_progress: false, needs_attention: false))
    }

    let flags = sidebarFlags(slot.desc)
    var cardTitle: String? = nil
    var cardBody: String? = nil
    var cardSha: String? = nil
    var cardTruncated: Bool? = nil
    var cardCategory: String? = nil
    var approvedTool: String? = nil
    var deniedTool: String? = nil
    var lastText: String? = nil
    var bodyJoined = ""
    var tailBannerNodes: [String] = []
    var failedTurnErr: String? = nil

    if flags.needsAttention || approveVerified || denyCard || !flags.inProgress {
        _ = axPress(slot.el)
        usleep(350_000)
        let card = inspectConfirmationCard(
            win,
            approveIfVerified: approveVerified,
            expectedCardSha256: expectedCardSha,
            sidebarNeedsAttention: flags.needsAttention,
            preferAlwaysAllow: preferAlwaysAllow,
            denyIfVerified: denyCard
        )
        cardTitle = card.title
        cardBody = card.body
        cardSha = card.sha256
        cardTruncated = card.truncated ? true : nil
        cardCategory = card.category
        approvedTool = card.approvedTool
        deniedTool = card.deniedTool

        if cardTitle == nil {
            let ft = inspectFailedTurnError(win, dismissIfPresent: false)
            if ft.present {
                failedTurnErr = ft.message ?? "未知服务端回合错误"
            }
        }

        var texts: [String] = []
        collectContentTexts(findContentContainer(win), out: &texts)
        let curWinTitle = axString(win, kAXTitleAttribute)
        let cleanTexts = texts.filter { !isUiChromeNoise($0, winTitle: curWinTitle) }
        bodyJoined = String(cleanTexts.joined(separator: "\n").suffix(4000))
        let latestTurn = extractLatestAssistantTurn(win)
        // 已检测到提问头时严格只取最新轮次助手回复，绝不回退抓取上一轮历史片段
        lastText = latestTurn.sawHeading ? latestTurn.text : (latestTurn.text ?? cleanTexts.last)
        tailBannerNodes = Array(cleanTexts.suffix(2))
    }

    let limitFlags = detectRateLimitOrQuotaFromNodes(tailBannerNodes)
    let hasStop = findStopButton(win) != nil
    if let ftErr = failedTurnErr, !flags.inProgress && !hasStop && cardTitle == nil {
        unlockAndEmit(HelperOutput(
            ok: false,
            code: 18,
            error: "Gemini.app 服务端回合错误: \(ftErr)",
            conv_id: convId,
            conv_found: true,
            in_progress: false,
            needs_attention: false,
            body_text: bodyJoined
        ))
    }
    let cardHandled = (approvedTool != nil || deniedTool != nil)
    unlockAndEmit(HelperOutput(
        ok: true,
        code: 0,
        rate_limited: limitFlags.rateLimited,
        quota_exhausted: limitFlags.quotaExhausted,
        conv_id: convId,
        conv_found: true,
        in_progress: flags.inProgress || hasStop,
        needs_attention: cardHandled ? false : (flags.needsAttention || cardTitle != nil),
        confirmation_title: cardTitle,
        confirmation_body: cardBody,
        confirmation_sha256: cardSha,
        confirmation_truncated: cardTruncated,
        card_category: cardCategory,
        approved_tool: approvedTool,
        denied_tool: deniedTool,
        last_assistant_text: lastText,
        body_text: bodyJoined
    ))
}

if cmd == "prepare-task-pool" {
    guard let mountDir = argValue("--dir"), !mountDir.isEmpty else {
        emitAndExit(HelperOutput(ok: false, code: 2, error: "prepare-task-pool 需要 --dir"))
    }
    let count = max(1, min(6, Int(argValue("--count") ?? "6") ?? 6))
    let modelCandidates = (argValue("--model") ?? "")
        .split(separator: ",")
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
    let uiLockFd = acquireUiDispatchLock()
    func unlockAndEmit(_ out: HelperOutput) -> Never {
        releaseUiDispatchLock(uiLockFd)
        emitAndExit(out)
    }

    let winRes = ensureSidebarWindow(axApp)
    guard let win = winRes.window else {
        unlockAndEmit(HelperOutput(ok: false, code: 12, error: winRes.error ?? "无法定位带侧边栏的任务工作窗口"))
    }
    _ = ensureSidebarOpen(win)
    var createdIds: [String] = []
    var lastServerErr: String? = nil
    var lastBoundFolder: String? = nil

    for idx in 1...count {
        let beforeIds = Set(listSidebarConvIds(win))
        pressWindowNewChatButton(axApp, win)
        _ = waitUntil(timeoutSec: 2.5, intervalMs: 100) {
            axFind(win, maxDepth: 15, pred: { axString($0, "AXIdentifier") == "chat-input-mode-assign" }) != nil ||
                isTaskModeComposer(axApp, win)
        }
        guard ensureTaskModeActive(axApp, win) else {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: "预建第 \(idx)/\(count) 个任务槽位时未能切换到 Gemini.app 任务模式",
                conv_ids: createdIds.isEmpty ? nil : createdIds,
                bound_folder: lastBoundFolder
            ))
        }

        let bindRes = bindTaskFolderInComposer(axApp, win, mountDir: mountDir)
        if !bindRes.ok {
            unlockAndEmit(HelperOutput(
                ok: false,
                code: 13,
                error: bindRes.error ?? "预建任务槽位绑定文件夹失败",
                conv_ids: createdIds.isEmpty ? nil : createdIds,
                bound_folder: lastBoundFolder,
                folder_bind_failed: true
            ))
        }
        lastBoundFolder = bindRes.boundPath

        if !modelCandidates.isEmpty {
            let modelSel = selectModelFromCandidates(axApp, win, candidates: modelCandidates, isTaskMode: true)
            if !modelSel.ok {
                restoreModelIfChanged(axApp, win, originalModel: modelSel.startModel)
                unlockAndEmit(HelperOutput(
                    ok: false,
                    code: 15,
                    error: "预建任务槽位切模失败：未能匹配目标候选模型 [\(modelCandidates.joined(separator: ", "))]",
                    model_actual: modelSel.actual.isEmpty ? nil : modelSel.actual,
                    available_models: modelSel.seen.isEmpty ? nil : modelSel.seen,
                    conv_ids: createdIds.isEmpty ? nil : createdIds,
                    bound_folder: lastBoundFolder
                ))
            }
        }

        let seed = "[gemini-subagents-pool slot=\(idx)/\(count) mount=\(mountDir)] 初始化子代理复用槽位，请仅回复 OK。"
        let sent = writeAndSendPrompt(win, prompt: seed)
        if !sent.ok {
            break
        }
        var newId: String? = nil
        _ = waitUntil(timeoutSec: 8.0, intervalMs: 250) {
            let nowIds = listSidebarConvIds(win)
            if let diff = nowIds.first(where: { !beforeIds.contains($0) }) {
                newId = diff
                return true
            }
            return false
        }
        if let cid = newId {
            createdIds.append(cid)
            // 观察 2.2s：若任务模式当前模型速报服务端错误卡片（如 1076），自动点“返回”清卡并尝试换模重试一次
            let sawErr = waitUntil(timeoutSec: 2.2, intervalMs: 150) {
                inspectFailedTurnError(win, dismissIfPresent: false).present
            }
            if sawErr {
                let ft1 = inspectFailedTurnError(win, dismissIfPresent: true)
                lastServerErr = ft1.message
                if ft1.dismissed {
                    let prevModel = readModelName(win)
                    setAppMainWindowQuietly(win)
                    if let nextItem = findMenuItem(axApp, titles: ["下一个模型", "Next Model"]) {
                        _ = axPress(nextItem)
                        _ = waitUntil(timeoutSec: 1.0, intervalMs: 80) {
                            let cur = readModelName(win)
                            return !cur.isEmpty && cur != prevModel
                        }
                    }
                    let switchedModel = readModelName(win)
                    if !switchedModel.isEmpty && switchedModel != prevModel && findComposerTextArea(win) != nil {
                        let retrySent = writeAndSendPrompt(win, prompt: seed)
                        if retrySent.ok {
                            let sawErr2 = waitUntil(timeoutSec: 2.5, intervalMs: 150) {
                                inspectFailedTurnError(win, dismissIfPresent: false).present
                            }
                            if sawErr2 {
                                let ft2 = inspectFailedTurnError(win, dismissIfPresent: true)
                                lastServerErr = ft2.message ?? lastServerErr
                            } else {
                                lastServerErr = nil
                            }
                        }
                    }
                }
            }
        }
        usleep(600_000)
    }

    let serverNote = lastServerErr != nil ? "；注意：Gemini.app 任务模式服务端返回错误: \(lastServerErr!)" : ""
    unlockAndEmit(HelperOutput(
        ok: !createdIds.isEmpty,
        code: createdIds.isEmpty ? 13 : 0,
        message: "已预建 \(createdIds.count)/\(count) 个后台任务复用槽位（已绑定关联目录: \(lastBoundFolder ?? mountDir)）\(serverNote)",
        conv_ids: createdIds,
        bound_folder: lastBoundFolder
    ))
}

emitAndExit(HelperOutput(ok: false, code: 2, error: "未知子命令: \(cmd)"))
