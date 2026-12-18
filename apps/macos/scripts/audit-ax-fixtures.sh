#!/bin/zsh
set -euo pipefail

if (( $# != 2 )); then
    echo "usage: $0 Lattice.app output.txt" >&2
    exit 64
fi

bundle=$1
bundle="${bundle:A}"
output=$2
executable="$bundle/Contents/MacOS/Lattice"
[[ -x "$executable" ]] || { echo "packaged Lattice executable is missing" >&2; exit 1; }
case "$output" in
    /*) ;;
    *) output="$(pwd)/$output" ;;
esac
mkdir -p "$(dirname -- "$output")"
scratch=$(mktemp "${TMPDIR:-/tmp}/lattice-ax-audit.XXXXXX")
current_pid=""
current_token=""
process_executable_matches() {
    local candidate=$1 command_path
    [[ "$candidate" == <1-> ]] || return 1
    command_path=$(ps -p "$candidate" -o comm= 2>/dev/null || true)
    [[ "$command_path" == "$executable" ]]
}
executable_process_pids() {
    local candidate
    for candidate in ${(f)"$(pgrep -x "${executable:t}" 2>/dev/null || true)"}; do
        if process_executable_matches "$candidate"; then
            print -r -- "$candidate"
        fi
    done
}
bundle_has_running_process() {
    local candidate
    for candidate in ${(f)"$(executable_process_pids)"}; do
        if process_executable_matches "$candidate"; then
            return 0
        fi
    done
    return 1
}
audit_process_matches() {
    local candidate=$1 process_environment
    [[ -n "$current_token" && "$candidate" == <1-> ]] || return 1
    process_executable_matches "$candidate" || return 1
    process_environment=$(ps eww -p "$candidate" -o command= 2>/dev/null || true)
    [[ " $process_environment " == *" LATTICE_AX_AUDIT_TOKEN=$current_token "* ]]
}
audit_process_pids() {
    local candidate
    for candidate in ${(f)"$(executable_process_pids)"}; do
        if audit_process_matches "$candidate"; then
            print -r -- "$candidate"
        fi
    done
}
terminate_audit_processes() {
    local candidate found
    [[ -n "$current_token" ]] || { current_pid=""; return; }

    for candidate in ${(f)"$(audit_process_pids)"}; do
        if audit_process_matches "$candidate"; then
            kill -TERM "$candidate" >/dev/null 2>&1 || true
        fi
    done
    for _ in {1..20}; do
        found=false
        for candidate in ${(f)"$(audit_process_pids)"}; do
            if audit_process_matches "$candidate"; then
                found=true
                break
            fi
        done
        [[ "$found" == false ]] && break
        sleep 0.05
    done
    # Re-enumerate so a second token-owned instance cannot escape escalation.
    for candidate in ${(f)"$(audit_process_pids)"}; do
        if audit_process_matches "$candidate"; then
            kill -KILL "$candidate" >/dev/null 2>&1 || true
        fi
    done
    for _ in {1..20}; do
        found=false
        for candidate in ${(f)"$(audit_process_pids)"}; do
            if audit_process_matches "$candidate"; then
                found=true
                break
            fi
        done
        [[ "$found" == false ]] && break
        sleep 0.05
    done
    current_pid=""
    [[ "$found" == false ]] && current_token=""
}
launch_audit_process() {
    local fixture=$1 appearance=$2 token=$3
    env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
        xcrun swift - "$bundle" "$fixture" "$appearance" "$token" <<'SWIFT'
import AppKit
import Foundation

guard CommandLine.arguments.count == 5 else {
    FileHandle.standardError.write(Data("invalid fixture launcher arguments\n".utf8))
    exit(64)
}

let bundleURL = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let fixture = CommandLine.arguments[2]
let appearance = CommandLine.arguments[3]
let token = CommandLine.arguments[4]
let configuration = NSWorkspace.OpenConfiguration()
configuration.activates = true
configuration.addsToRecentItems = false
configuration.createsNewApplicationInstance = true
configuration.arguments = ["-ApplePersistenceIgnoreState", "YES"]
configuration.environment = [
    "LATTICE_UI_FIXTURE": fixture,
    "LATTICE_UI_APPEARANCE": appearance,
    "LATTICE_AX_AUDIT_TOKEN": token,
]

final class LaunchResult: @unchecked Sendable {
    private let lock = NSLock()
    private var application: NSRunningApplication?
    private var error: Error?

    func finish(application: NSRunningApplication?, error: Error?) {
        lock.lock()
        self.application = application
        self.error = error
        lock.unlock()
    }

    func snapshot() -> (NSRunningApplication?, Error?) {
        lock.lock()
        defer { lock.unlock() }
        return (application, error)
    }
}

let result = LaunchResult()
NSWorkspace.shared.openApplication(at: bundleURL, configuration: configuration) {
    application, error in
    result.finish(application: application, error: error)
}

let deadline = Date(timeIntervalSinceNow: 15)
var snapshot = result.snapshot()
while snapshot.0 == nil, snapshot.1 == nil, Date() < deadline {
    _ = RunLoop.current.run(
        mode: .default,
        before: min(deadline, Date(timeIntervalSinceNow: 0.05))
    )
    snapshot = result.snapshot()
}
if let application = snapshot.0 {
    print(application.processIdentifier)
} else {
    let detail = snapshot.1.map(String.init(describing:)) ?? "launch timed out"
    FileHandle.standardError.write(Data("fixture launch failed: \(detail)\n".utf8))
    exit(1)
}
SWIFT
}
cleanup() {
    terminate_audit_processes
    rm -f "$scratch"
}
trap cleanup EXIT HUP INT TERM

fixtures=(
    "chat-empty-medium|1120|720|light"
    "attachments-medium|1120|720|dark"
    "clarification-medium|1120|720|light"
    "reconnect-medium|1120|720|light"
    "success-result-large|1440|900|light"
    "advanced-three-pane-large|1440|900|light"
    "assistant-focus-large|1440|900|light"
    "accessibility-large-text-medium|1180|780|accessibility"
    "history-restore-regeneration|1440|900|light"
    "history-diverged-remote|1440|900|light"
    "history-merge-conflict-accessibility|1440|900|accessibility"
    "history-operation-cancellation|1440|900|light"
)
failed=0
for fixture_spec in "${fixtures[@]}"; do
    IFS='|' read -r fixture width height appearance <<< "$fixture_spec"
    fixture_appearance=$appearance
    [[ "$appearance" == accessibility ]] && fixture_appearance=light
    if bundle_has_running_process; then
        echo "FAIL $fixture: the audited bundle already has a running process" >> "$scratch"
        failed=1
        continue
    fi
    current_token=$(uuidgen | tr '[:upper:]' '[:lower:]')
    if ! current_pid=$(
        launch_audit_process "$fixture" "$fixture_appearance" "$current_token"
    ); then
        echo "FAIL $fixture: LaunchServices could not start the fixture bundle" >> "$scratch"
        failed=1
        terminate_audit_processes
        continue
    fi
    if [[ "$current_pid" != <1-> ]]; then
        echo "FAIL $fixture: LaunchServices returned an invalid fixture PID" >> "$scratch"
        failed=1
        terminate_audit_processes
        continue
    fi
    process_ready=false
    for _ in {1..50}; do
        if audit_process_matches "$current_pid"; then
            process_ready=true
            break
        fi
        sleep 0.1
    done
    if [[ "$process_ready" != true ]]; then
        echo "FAIL $fixture: launched fixture PID failed executable/token validation" >> "$scratch"
        failed=1
        terminate_audit_processes
        continue
    fi

    window_ready=false
    for _ in {1..50}; do
        if osascript - "$current_pid" "$width" "$height" <<'APPLESCRIPT' >/dev/null 2>&1
on run argv
  set targetPID to item 1 of argv as integer
  set targetWidth to item 2 of argv as integer
  set targetHeight to item 3 of argv as integer
  tell application "System Events"
    set size of first window of (first application process whose unix id is targetPID) to {targetWidth, targetHeight}
  end tell
end run
APPLESCRIPT
        then
            window_ready=true
            break
        fi
        sleep 0.1
    done
    if [[ "$window_ready" != true ]]; then
        echo "FAIL $fixture: fixture window did not appear" >> "$scratch"
        failed=1
    else
        sleep 1
        if [[ "$fixture" == assistant-focus-large ]]; then
            if ! osascript - "$current_pid" <<'APPLESCRIPT' >/dev/null 2>&1
on run argv
  set targetPID to item 1 of argv as integer
  tell application "System Events"
    set targetProcess to first application process whose unix id is targetPID
    set frontmost of targetProcess to true
    keystroke "l" using command down
  end tell
end run
APPLESCRIPT
            then
                echo "FAIL $fixture: could not invoke Command-L" >> "$scratch"
                failed=1
            fi
            # Switching from a non-Assistant fixture tab now mounts the full
            # conversation surface before the AppKit composer can accept
            # first responder. Give that transition one animation frame plus
            # layout headroom on slower CI hosts.
            sleep 1
        fi
        if ! xcrun swift - "$current_pid" "$fixture" >> "$scratch" <<'SWIFT'
import ApplicationServices
import Foundation

let processID = pid_t(CommandLine.arguments[1])!
let fixture = CommandLine.arguments[2]
let application = AXUIElementCreateApplication(processID)
let interactiveRoles: Set<String> = [
    kAXButtonRole as String,
    kAXCheckBoxRole as String,
    kAXRadioButtonRole as String,
    kAXPopUpButtonRole as String,
    kAXMenuButtonRole as String,
    kAXTextFieldRole as String,
    kAXTextAreaRole as String,
    kAXComboBoxRole as String,
    kAXSliderRole as String,
    kAXMenuItemRole as String,
    "AXLink",
    kAXDisclosureTriangleRole as String,
]
let standardWindowSubroles: Set<String> = [
    kAXCloseButtonSubrole as String,
    kAXMinimizeButtonSubrole as String,
    kAXZoomButtonSubrole as String,
    kAXFullScreenButtonSubrole as String,
    // AppKit exposes these native scrollbar affordances as untitled buttons;
    // their subroles are the semantic accessibility names.
    "AXIncrementArrow",
    "AXDecrementArrow",
    "AXIncrementPage",
    "AXDecrementPage",
]

func attribute(_ element: AXUIElement, _ name: CFString) -> CFTypeRef? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name, &value) == .success else { return nil }
    return value
}

func text(_ element: AXUIElement, _ name: CFString) -> String? {
    guard let value = attribute(element, name) else { return nil }
    if let string = value as? String {
        let trimmed = string.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : String(trimmed.prefix(160))
    }
    if let number = value as? NSNumber { return number.stringValue }
    return nil
}

func children(_ element: AXUIElement) -> [AXUIElement] {
    attribute(element, kAXChildrenAttribute as CFString) as? [AXUIElement] ?? []
}

func actionNames(_ element: AXUIElement) -> [String] {
    var names: CFArray?
    guard AXUIElementCopyActionNames(element, &names) == .success else { return [] }
    return names as? [String] ?? []
}

var nodeCount = 0
var unlabeled: [String] = []
var sidebarLabels: [String] = []
var controls: [String] = []
var controlLabels: [String] = []
var menuItemLabels: [String] = []
var readingOrder: [String] = []
var accessibilityText: [String] = []
var auditFailures: [String] = []

func visit(_ element: AXUIElement, depth: Int) {
    guard depth < 40, nodeCount < 8_000 else { return }
    nodeCount += 1
    let role = text(element, kAXRoleAttribute as CFString) ?? "AXUnknown"
    // The application menu bar contains OS-owned recent items, services, and
    // separator rows. It is neither the fixture window nor stable product UI.
    guard role != (kAXMenuBarRole as String) else { return }
    let subrole = text(element, kAXSubroleAttribute as CFString) ?? ""
    let title = text(element, kAXTitleAttribute as CFString)
    let description = text(element, kAXDescriptionAttribute as CFString)
    let help = text(element, kAXHelpAttribute as CFString)
    let value = text(element, kAXValueAttribute as CFString)
    let elementText = [title, description, help, value].compactMap { $0 }
    accessibilityText.append(contentsOf: elementText)
    let label = title ?? description ?? help ?? value
    if interactiveRoles.contains(role), !standardWindowSubroles.contains(subrole) {
        controls.append(
            "\(role)|\(label ?? "<unlabeled>")|help=\(help ?? "-")|value=\(value ?? "-")"
        )
        if let label {
            controlLabels.append(label)
            if role == (kAXMenuItemRole as String) { menuItemLabels.append(label) }
            if label.lowercased().contains("sidebar") { sidebarLabels.append(label) }
        } else if !actionNames(element).isEmpty {
            // A menu separator has AXMenuItemRole but no actions and is not an
            // interactive control. Action-bearing elements still require a
            // stable accessible name.
            unlabeled.append("\(role) \(subrole)")
        }
    }
    if role == (kAXStaticTextRole as String), let label {
        readingOrder.append(label)
    }
    for child in children(element) { visit(child, depth: depth + 1) }
}

func findControl(
    _ element: AXUIElement,
    named expected: String,
    depth: Int,
    visited: inout Int
) -> AXUIElement? {
    guard depth < 40, visited < 8_000 else { return nil }
    visited += 1
    let role = text(element, kAXRoleAttribute as CFString) ?? "AXUnknown"
    guard role != (kAXMenuBarRole as String) else { return nil }
    let label = text(element, kAXTitleAttribute as CFString)
        ?? text(element, kAXDescriptionAttribute as CFString)
        ?? text(element, kAXHelpAttribute as CFString)
        ?? text(element, kAXValueAttribute as CFString)
    if interactiveRoles.contains(role),
       label?.caseInsensitiveCompare(expected) == .orderedSame
    {
        return element
    }
    for child in children(element) {
        if let found = findControl(
            child,
            named: expected,
            depth: depth + 1,
            visited: &visited
        ) {
            return found
        }
    }
    return nil
}

func scrollToPosition(
    _ element: AXUIElement,
    value: Double,
    depth: Int,
    visited: inout Int
) -> Bool {
    guard depth < 40, visited < 8_000 else { return false }
    visited += 1
    if text(element, kAXRoleAttribute as CFString) == (kAXMenuBarRole as String) {
        return false
    }
    var changed = false
    if text(element, kAXRoleAttribute as CFString) == (kAXScrollBarRole as String),
       AXUIElementSetAttributeValue(
           element,
           kAXValueAttribute as CFString,
           NSNumber(value: value)
       ) == .success
    {
        changed = true
    }
    for child in children(element) {
        if scrollToPosition(child, value: value, depth: depth + 1, visited: &visited) {
            changed = true
        }
    }
    return changed
}

func containsText(_ values: [String], _ required: String) -> Bool {
    values.contains {
        $0.range(
            of: required,
            options: [.caseInsensitive, .diacriticInsensitive]
        ) != nil
    }
}

visit(application, depth: 0)
if fixture == "assistant-focus-large" {
    var focusedRole: String?
    var focusedLabel: String?
    var focusedComposer = false
    for _ in 0 ..< 20 {
        if let focusedValue = attribute(
            application,
            kAXFocusedUIElementAttribute as CFString
        ), CFGetTypeID(focusedValue) == AXUIElementGetTypeID() {
            let focused = unsafeDowncast(focusedValue, to: AXUIElement.self)
            focusedRole = text(focused, kAXRoleAttribute as CFString)
            focusedLabel = text(focused, kAXTitleAttribute as CFString)
                ?? text(focused, kAXDescriptionAttribute as CFString)
                ?? text(focused, kAXHelpAttribute as CFString)
            let isEditableText = focusedRole == (kAXTextAreaRole as String)
                || focusedRole == (kAXTextFieldRole as String)
            if isEditableText,
               focusedLabel?.caseInsensitiveCompare("Message composer") == .orderedSame
            {
                focusedComposer = true
                break
            }
        }
        Thread.sleep(forTimeInterval: 0.1)
    }
    if !focusedComposer {
        auditFailures.append(
            "Command-L focused \(focusedRole ?? "no role") '\(focusedLabel ?? "an unlabeled element")' instead of the editable Message composer"
        )
    }
}
let duplicateSidebarLabels = Dictionary(grouping: sidebarLabels, by: { $0 })
    .filter { $0.value.count > 1 }
var synchronizeMenuInspected = false
if fixture == "history-diverged-remote" {
    var visited = 0
    if let synchronize = findControl(
        application,
        named: "Synchronize",
        depth: 0,
        visited: &visited
    ) {
        let result = AXUIElementPerformAction(synchronize, kAXPressAction as CFString)
        if result == .success {
            Thread.sleep(forTimeInterval: 0.25)
            visit(application, depth: 0)
            synchronizeMenuInspected = true
        } else {
            auditFailures.append(
                "could not press Synchronize menu (AXError \(result.rawValue))"
            )
        }
    } else {
        auditFailures.append("Synchronize menu was not exposed for inspection")
    }
}
if fixture.hasPrefix("history-") {
    // Lazy SwiftUI history stacks expose only the current viewport. Audit the
    // start, middle, and end so every explicit control and truth label is
    // inspected regardless of the process's initial scroll position.
    for position in [0.0, 0.5, 1.0] {
        var visited = 0
        if scrollToPosition(
            application,
            value: position,
            depth: 0,
            visited: &visited
        ) {
            Thread.sleep(forTimeInterval: 0.2)
            visit(application, depth: 0)
        }
    }
}

var requiredControlLabels: [String] = []
var requiredMenuItemLabels: [String] = []
var requiredReadingText: [String] = []
var requiredAccessibilityText: [String] = []
switch fixture {
case "clarification-medium":
    requiredControlLabels = [
        "Assistant", "M4", "#10", "Message composer", "Send", "Attach Files",
    ]
    requiredReadingText = ["Which mounting-hole standard should I use?"]
    requiredAccessibilityText = ["Type / for commands", "Compressor Wheel"]
case "reconnect-medium":
    requiredControlLabels = [
        "Assistant", "Reconnect", "Message composer", "Stop", "Attach Files",
    ]
    requiredReadingText = [
        "Connection interrupted after event 12", "Reconnect from the last received event",
    ]
    requiredAccessibilityText = ["Type / for commands", "Compressor Wheel"]
case "advanced-three-pane-large":
    requiredControlLabels = [
        "Hide Evidence", "Assistant", "Evidence", "Message composer", "Send", "Attach Files",
    ]
    requiredReadingText = ["Model Stage", "turbocharger compressor wheel"]
    requiredAccessibilityText = ["Type / for commands", "Compressor Wheel"]
case "assistant-focus-large":
    requiredControlLabels = ["Assistant", "Message composer", "Send", "Attach Files"]
    requiredReadingText = ["Model Stage"]
    requiredAccessibilityText = ["Type / for commands", "Compressor Wheel"]
case "history-restore-regeneration":
    requiredControlLabels = [
        "Local", "Refresh", "New restore branch name", "Restore as fresh run",
    ]
    requiredReadingText = [
        "Design History", "History bytes", "Pointers only",
        "Restore never rewinds a branch",
    ]
    requiredAccessibilityText = [
        "Design history workspace", "Current local state", "Recent commits",
        "Refine mounting clearances", "main", "mounting/right",
        String(repeating: "b", count: 64),
        "Accepted fresh regeneration run fixture-run-restored",
    ]
case "history-diverged-remote":
    requiredControlLabels = [
        "Remotes", "Inspect branches", "Synchronize",
        "Remote branch main, diverged, 2 ahead and 1 behind",
        "Compare tips", "Preview merge",
    ]
    requiredMenuItemLabels = ["Fetch", "Publish", "Push", "Pull"]
    requiredReadingText = [
        "Design History", "Selected: origin/main",
        "Diverged history is never pulled or merged automatically",
    ]
    requiredAccessibilityText = [
        "Design history workspace", "Configure remote",
        "Remote branch status · origin", "Fixture remote location redacted",
        "origin/main",
    ]
case "history-merge-conflict-accessibility":
    requiredControlLabels = [
        "Compare", "Base selector", "Head selector",
        "Ours selector", "Theirs selector", "Preview merge",
    ]
    requiredReadingText = [
        "Design History", "A preview never publishes a merge",
        "Conflicts need resolution", "Conflicts",
        "impeller-body · dimensions.width_mm",
        "Both branches changed the authored width",
        "Base: 46", "Ours: 48", "Theirs: 52",
    ]
    requiredAccessibilityText = [
        "Design history workspace", "Compare authored state",
        "Preview merge", "Merge preview",
        String(repeating: "a", count: 64),
        String(repeating: "b", count: 64),
        String(repeating: "c", count: 64),
    ]
case "history-operation-cancellation":
    requiredControlLabels = ["Operations", "Refresh", "Cancel operation"]
    requiredReadingText = [
        "Design History", "Operations are durable server records",
        "Cancellation requested; wait for the durable result",
    ]
    requiredAccessibilityText = [
        "Design history workspace", "Fetch · origin", "Running",
    ]
default:
    break
}

for required in requiredControlLabels
where !controlLabels.contains(where: {
    $0.caseInsensitiveCompare(required) == .orderedSame
}) {
    auditFailures.append("missing required control '\(required)'")
}
for required in requiredMenuItemLabels
where !menuItemLabels.contains(where: {
    $0.caseInsensitiveCompare(required) == .orderedSame
}) {
    auditFailures.append("missing required AXMenuItem '\(required)'")
}
for required in requiredReadingText where !containsText(readingOrder, required) {
    auditFailures.append("missing required reading text '\(required)'")
}
for required in requiredAccessibilityText
where !containsText(accessibilityText, required) {
    auditFailures.append("missing required accessibility text '\(required)'")
}

print("FIXTURE \(fixture)")
print("NODES \(nodeCount) CONTROLS \(controls.count)")
var printedControls = Set<String>()
for control in controls where printedControls.insert(control).inserted {
    print("CONTROL \(control)")
}
var printedReading = Set<String>()
for item in readingOrder where printedReading.insert(item).inserted {
    print("READING \(item)")
}
if synchronizeMenuInspected {
    print("ACTION pressed Synchronize menu only; no menu item was activated")
}
if nodeCount == 0 { auditFailures.append("no accessibility elements were exposed") }
if !unlabeled.isEmpty {
    auditFailures.append(
        "unlabeled interactive elements: \(unlabeled.joined(separator: ", "))"
    )
}
if !duplicateSidebarLabels.isEmpty {
    auditFailures.append(
        "duplicate sidebar controls: \(duplicateSidebarLabels.keys.sorted().joined(separator: ", "))"
    )
}
if !auditFailures.isEmpty {
    for failure in auditFailures { print("FAIL \(failure)") }
    exit(2)
}
print("PASS all interactive elements are named; no duplicate sidebar control")
if !requiredControlLabels.isEmpty {
    print("PASS fixture-specific accessibility controls and text are present")
}
SWIFT
        then
            failed=1
        fi
    fi
    terminate_audit_processes
done

mv "$scratch" "$output"
scratch=""
[[ $failed -eq 0 ]] || { echo "Accessibility audit failed; see $output" >&2; exit 1; }
printf 'Accessibility audit passed: %s\n' "$output"
