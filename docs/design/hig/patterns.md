# Apple HIG interaction-pattern rules for macOS

## [Settings](https://developer.apple.com/design/human-interface-guidelines/settings)

- [all] Choose defaults that give the best experience to the largest number of people without requiring configuration.
- [all] Minimize the number of settings.
- [all] Detect setup information the system already provides instead of asking for it, including appearance and connected-device state.
- [all] Respect systemwide accessibility, scrolling, authentication, appearance, language, and region choices; do not duplicate them as app settings.
- [all] Put only general options that affect the overall experience and change infrequently in the app’s Settings area. — SwiftUI: `Settings`; Foundation: `UserDefaults`
- [all] Put task-specific options beside the content or task they affect, including view visibility, collection order, and filters; do not put them in Settings.
- [all] Put only the rarest app options in the system-provided Settings app, and provide an in-app button that opens that location when useful.
- [macOS] **Provide an App-menu Settings command that opens the custom Settings window and responds to Command–Comma.** — SwiftUI: `Settings`
- [macOS] **Keep document-level state out of app Settings; put document-level options in the File menu and persist them with the document rather than in `UserDefaults`.** — SwiftUI: `FileDocument`/`DocumentGroup`; AppKit: `NSDocument`
- [macOS] Do not place a Settings button in a document window toolbar; reserve toolbar space for frequently used, essential commands.
- [macOS] Disable the Settings window’s minimize and maximize controls because it is quickly reopened with Command–Comma and sizes itself to the current pane. — AppKit: `NSWindow.standardWindowButton(_:)`
- [macOS] Use a noncustomizable, always-visible Settings toolbar whose selected item always identifies the active pane. — AppKit: `NSToolbar.allowsUserCustomization = false`
- [macOS] Group related settings into panes and use toolbar items to switch panes when multiple groups are necessary.
- [macOS] Set the Settings window title to the visible pane’s title; if there is only one pane, title it “App Name Settings.”
- [macOS] Reopen the Settings window to the pane the person viewed most recently.

## [Searching](https://developer.apple.com/design/human-interface-guidelines/searching)

- [all] Use a standard search field for in-app search. — SwiftUI: `.searchable()`
- [all] Give search a primary position in a view when search is important.
- [all] Provide one clearly identified location that searches all app content; add local search only for clearly distinct sections.
- [all] Display the current search scope with descriptive placeholder text, scope controls or tokens, or a title. — SwiftUI: `.searchable(prompt:)`, `.searchScopes(_:)`, `.searchCompletion(_:)`
- [all] Offer relevant recent searches, predictive suggestions, completions, or corrections to reduce typing. — SwiftUI: `.searchSuggestions(_:)`, `.searchCompletion(_:)`
- [all] Treat an in-view local search as a filter of that view and label its scope clearly.
- [all] Assess privacy before showing search history; if history is visible, provide a clear action to delete it.
- [macOS] Index app content and descriptive metadata so people can find it in Spotlight without opening the app. — Core Spotlight: `CSSearchableIndex`, `CSSearchableItem`
- [macOS] Define metadata for every custom file type by supplying a Spotlight File Importer. — Core Spotlight: `CSImportExtension`
- [macOS] Use Spotlight for advanced contextual file searches when appropriate, including searches based on the current selection.
- [macOS] Prefer system open and save panels, which already search and filter the file system. — AppKit: `NSOpenPanel`, `NSSavePanel`
- [macOS] Supply Quick Look previews for custom file types so Finder, Spotlight, and other apps can preview documents. — Quick Look: `QLThumbnailGenerator`/Quick Look preview extensions

## [Undo and redo](https://developer.apple.com/design/human-interface-guidelines/undo-and-redo)

- [all] **Register every reversible content mutation that people may expect to reverse with the active document’s undo manager.** — Foundation: `UndoManager.registerUndo(withTarget:handler:)`; SwiftUI: `EnvironmentValues.undoManager`
- [all] **Name each undoable operation precisely enough that people can predict its result, such as “Undo Typing” or “Redo Bold.”** — Foundation: `UndoManager.setActionName(_:)`
- [all] Show the result of every undo and redo; if the affected content is offscreen, reveal or scroll to it.
- [all] Support multiple levels of undo and redo rather than limiting people to one operation. — Foundation: `UndoManager.levelsOfUndo`
- [all] Preserve enough undo history to reverse actions back to a logical boundary such as opening the document or saving work.
- [all] Group discrete but related incremental adjustments into one undoable action when reversing them individually would be burdensome. — Foundation: `UndoManager.beginUndoGrouping()`/`endUndoGrouping()`
- [all] Offer an explicit revert-to-opened or revert-to-saved operation when reversing all changes since that boundary is useful. — AppKit: `NSDocument.revert(toContentsOf:ofType:)`
- [all] Use standard system symbols and toolbar placement if dedicated Undo and Redo buttons are genuinely necessary.
- [all] Integrate undo with document state so undoing or redoing updates the document’s edited state and save behavior. — Foundation: `UndoManager`; AppKit: `NSDocument.undoManager`
- [macOS] Put Undo and Redo at the top of the Edit menu. — SwiftUI: `CommandGroup(replacing: .undoRedo)` only when custom behavior is required
- [macOS] Support Command–Z for Undo and Shift–Command–Z for Redo.

## [Entering data](https://developer.apple.com/design/human-interface-guidelines/entering-data)

- [all] Pre-gather available information and ask people to enter only data the system cannot provide automatically or with permission.
- [all] Support every applicable input method so people can use the keyboard, pointer, pasteboard, or drag and drop.
- [all] Label every requested value clearly, using a descriptive label, an example prompt, or both. — SwiftUI: `TextField(_:text:prompt:)`
- [all] Prefill reasonable nonsecret defaults when doing so reduces decisions and typing.
- [all] Obscure sensitive text while it is entered. — SwiftUI: `SecureField`
- [all] Never prepopulate a password field; require entry or use biometric, passkey, or keychain authentication.
- [all] Offer a picker, menu, or other finite-choice control instead of free-form text whenever the valid choices are known. — SwiftUI: `Picker`, `Menu`
- [all] Accept data through paste and drag and drop whenever applicable. — SwiftUI: `.pasteDestination(for:action:validator:)`, `.dropDestination(for:action:isTargeted:)`
- [all] Validate each field as its value changes and show actionable feedback immediately rather than after form submission. — SwiftUI: `onChange(of:)`, `FormatStyle`
- [all] Use numeric formatters to constrain numeric fields and format decimals, percentages, currency, and other quantities correctly. — Foundation: `NumberFormatter`; SwiftUI: `TextField(value:format:)`
- [all] Keep Next, Continue, or equivalent progression unavailable until all required data is valid.
- [macOS] Show an expansion tooltip when a field clips or truncates entered text. — AppKit: `NSTextField.allowsExpansionToolTips`; SwiftUI: `.help(_:)` for ordinary help text

## [File management](https://developer.apple.com/design/human-interface-guidelines/file-management)

- [macOS] Put New and Open in the File menu and support their standard keyboard shortcuts. — SwiftUI: `DocumentGroup`; AppKit: `NSDocumentController`
- [macOS] Put the action for creating a document in the File menu rather than adding an unrelated Add button to the window.
- [macOS] Use the Finder-like default file browser unless an important requirement justifies a custom browser. — AppKit: `NSOpenPanel`, `NSSavePanel`
- [macOS] If a custom browser is necessary, preserve the Finder’s familiar file-system structure and let people navigate beyond the initially suggested location.
- [macOS] Make a custom open interface convenient with Open Recent, relevant filters, and multiple selection where applicable. — AppKit: `NSDocumentController.recentDocumentURLs`, `NSOpenPanel.allowedContentTypes`, `allowsMultipleSelection`
- [macOS] Rename an open panel’s confirmation button to the actual action, such as “Insert,” when the operation is not simply opening a document. — AppKit: `NSOpenPanel.prompt`
- [all] Preserve work automatically with periodic saves and saves on close or app switching; do not normally require an explicit Save action. — SwiftUI: `FileDocument`/`ReferenceFileDocument`; AppKit: `NSDocument.autosavesInPlace`
- [all] Make people’s work remain preserved unless they explicitly cancel or delete it.
- [all] Hide filename extensions by default, respect the person’s choice to reveal them, and apply that choice consistently in every open and save interface.
- [macOS] Provide a save panel that lets people choose filename, location, and supported format. — AppKit: `NSSavePanel`; SwiftUI document scenes: `FileDocument`
- [macOS] Title a new unnamed document “Untitled” until the person assigns a name.
- [macOS] Default save browsing to a logical location without preventing the person from choosing another location.
- [macOS] Put useful, operation-specific settings in a save panel accessory view only when they extend rather than duplicate system save behavior. — AppKit: `NSSavePanel.accessoryView`
- [all] Use Quick Look to preview supported or unsupported attached files without forcing people to leave the app. — Quick Look: `QLPreviewPanel`, `QLPreviewView`
- [all] Generate Quick Look previews for custom formats so Finder, Files, and Spotlight can show the documents. — Quick Look thumbnail/preview extensions
- [macOS] Use a Finder Sync extension only to expose synchronization status and controls in Finder, such as badges, contextual commands, and global sync actions. — AppKit: `FIFinderSyncController`
- [macOS] Honor “Ask to keep changes when closing documents”: when autosave is disabled, disclose unsaved changes and present a save dialog on close, quit, logout, or restart. — AppKit: `NSDocument`
- [macOS] Show an unsaved-state dot on the document window close button and beside the Window-menu document name only when autosave is off and changes are unsaved.
- [macOS] Do not show the unsaved-state dot while autosave is on.
- [macOS] If “Edited” is appended to the title, remove it immediately after autosave or explicit save.

## [Drag and drop](https://developer.apple.com/design/human-interface-guidelines/drag-and-drop)

- [all] Support drag and drop throughout the app wherever content can reasonably move, copy, or be imported. — SwiftUI: `.draggable(_:)`, `.dropDestination(for:action:isTargeted:)`; legacy SwiftUI: `.onDrag`, `.onDrop`
- [all] Use system text fields and text views to obtain their built-in drag-and-drop behavior.
- [all] Provide menu or keyboard alternatives for every drag-and-drop operation.
- [all] Move content by default when source and destination are the same container; copy it when containers differ; always copy between apps.
- [all] Change the move/copy defaults only when the alternative is clearly expected and less likely to cause frustration or data loss.
- [all] Support dragging multiple selected items as a group where the content model allows it.
- [all] Make every completed drag-and-drop operation undoable; if undo is impossible, confirm before completion or provide another reversal mechanism. — Foundation: `UndoManager`
- [all] Offer dragged representations from highest to lowest fidelity so the destination can choose the richest format it accepts. — Core Transferable: `Transferable`, `TransferRepresentation`
- [all] For rich engineering objects, offer the native transferable representation first and an interoperable image or file representation afterward. — Core Transferable: `TransferRepresentation`
- [all] Support spring loading when hovering over a control is a useful way to expose its destination.
- [all] Show a translucent drag image after about three points of drag movement and keep it visible through the drop.
- [all] Modify the drag image only when doing so clarifies the predicted drop result; do not make it change constantly or radically.
- [all] Flock multiple drag images so people can verify the dragged set, then ungroup them on drop.
- [all] Highlight an eligible destination or show an insertion point only while acceptable content is over it.
- [all] Show no accepting highlight, or show `circle.slash`, while content is over an invalid destination.
- [all] If several destinations are possible, identify only the destination currently targeted.
- [all] Animate failed or invalid drops back to the source, or visibly dissolve them, so failure is unmistakable.
- [all] Autoscroll a scrollable destination while dragged content approaches its edge, and stop autoscrolling when the drag leaves the container.
- [all] Accept the richest supported representation of dropped content and extract only the fields relevant to the destination.
- [macOS] Evaluate the Option key at drop time: copy within the same container only while Option remains held. — AppKit: `NSDraggingInfo.draggingSourceOperationMask()`
- [all] Show transfer progress for slow drops and reserve the final insertion location with a placeholder in lists, tables, or collections.
- [all] If a drop launches a task such as printing or processing, show that the task started and continue reporting progress.
- [all] Preserve dropped text styling when source and destination support the same styles; otherwise apply the destination style.
- [all] Keep dropped content selected in the destination so it can be acted on immediately.
- [all] After moving within one container, remove the source content; after copying within it, deselect the source copy; after dropping into a different container, deselect the source.
- [macOS] Allow content to be dragged to Finder in a format the app can later reopen; use a clipping only when a normal reusable format is unavailable. — AppKit drag and drop; `NSFilePromiseProvider`
- [macOS] Allow selected content in an inactive window to be dragged without first activating that window.
- [macOS] Allow an individual unselected item in an inactive window to be dragged without disturbing its background selection when possible.
- [macOS] Badge a multi-item drag with the accepted item count, and update the badge if the current destination accepts only a subset.
- [macOS] Use the standard drag-copy, drag-link, disappearing-item, and not-allowed pointers to predict the result. — AppKit: `NSCursor.dragCopy`, `.dragLink`, `.disappearingItem`, `.operationNotAllowed`
- [macOS] Let a person select and begin dragging one item in a single motion without an artificial pause.

## [Going full screen](https://developer.apple.com/design/human-interface-guidelines/going-full-screen)

- [all] Support full screen when concentration, media immersion, or an in-depth task benefits from a distraction-free environment.
- [all] Adapt layout proportions subtly for the larger full-screen area; do not programmatically resize the window during the transition.
- [all] Keep essential task and navigation controls persistently visible or easy to reveal without leaving full screen.
- [macOS] Keep the Dock revealable in full screen except in a game. — AppKit: do not use `NSApplication.PresentationOptions.hideDock` for ordinary apps
- [all] Save and restore the person’s context after they switch away from and return to full screen.
- [all] Pause attention-dependent activity when a person switches away, then resume from the same point when they return.
- [all] Never exit full screen automatically merely because the person switches apps or finishes an immersive activity.
- [all] Hide toolbars and navigation controls temporarily only when content is the primary focus, and restore them with a familiar pointer or gesture action.
- [all] Keep toolbars and navigation controls visible whenever they are essential to navigation or task completion.
- [macOS] Use the system full-screen implementation so window layout accommodates every Mac display, including camera housings. — AppKit: `NSWindow.toggleFullScreen(_:)`, `NSWindow.CollectionBehavior`
- [macOS] Never change the display mode merely because a window enters full screen.
- [macOS] Let the person enter full screen through the green window control, View menu command, or Control–Command–F; do not replace these with a custom window-mode menu. — AppKit: `NSWindow.toggleFullScreen(_:)`

## [Multitasking](https://developer.apple.com/design/human-interface-guidelines/multitasking)

- [all] Keep the app functional when used alongside other apps; do not opt out of ordinary multitasking.
- [all] Save and restore the active task, selection, navigation, document, and window context because multitasking can start at any time. — SwiftUI: `SceneStorage`, `StateRestoration`; AppKit: `NSWindowRestoration`
- [all] Pause activities that require attention or active participation when the person switches away, and resume at the same point.
- [all] Pause primary audio indefinitely when another primary audio source interrupts it.
- [all] Duck or briefly pause audio for short interruptions, then restore the original volume or playback afterward.
- [all] Finish person-initiated, input-free tasks such as downloads or processing in the background before suspending.
- [all] Notify people of background completion only for important or time-sensitive tasks that require a next step; let routine task status wait until they return.
- [macOS] Design every app window to coexist with other app windows because multitasking is the default Mac experience.
- [macOS] Preserve system-provided active, inactive, main, and key window appearances rather than simulating custom window-state effects. — AppKit: `NSWindow.isKeyWindow`, `NSWindow.isMainWindow`

## [Offering help](https://developer.apple.com/design/human-interface-guidelines/offering-help)

- [all] **Base the form of help on task complexity: use a succinct inline explanation for one- or two-step tasks and a tutorial for complex or multistep tasks.**
- [all] **Attach help to the exact action or task in progress, and make it easy to dismiss or bypass.**
- [all] **Use platform-correct, context-relevant terminology and imagery consistently throughout the interface and help content.**
- [all] Make every help item inclusive.
- [all] Do not explain how standard controls or interaction patterns work; explain the app-specific action they perform.
- [all] Orient people quickly when a control or input method is unique or nonstandard, preferring animation or graphics over lengthy instructions.
- [all] Use a transient tip only for a new, less-obvious, or faster way to complete a simple feature. — TipKit: `Tip`
- [all] Use a popover tip when preserving content flow matters and an inline tip when surrounding information must remain visible. — TipKit: `popoverTip(_:)`, `TipView`
- [all] Point an annotation-style inline tip at a specific interface element; use a hint-style tip when no specific element is involved.
- [all] Do not use a tip for a feature requiring more than three actions.
- [all] Write each tip as one or two short, direct, actionable sentences that explain the feature and how to use it.
- [all] Exclude promotional text and information from unrelated features or flows from tips.
- [all] Gate each tip with parameter- or event-based eligibility rules so it appears only to people who may benefit. — TipKit: `#Rule`, `Tips.Event`
- [all] Do not show a feature-discovery tip after the person has already used that feature.
- [all] Set a reasonable cadence across multiple tips, such as no more than one tip in 24 hours. — TipKit: `Tips.ConfigurationOption.DisplayFrequency`
- [all] If a familiar image or symbol helps identify the feature, use its filled variant in the tip.
- [all] Do not duplicate in a tip the same image already shown by the interface element it points to.
- [all] Add a tip button only to open relevant settings, setup, or deeper information; do not add unrelated actions.
- [macOS] **Give every unfamiliar icon-only or vocabulary-heavy control a concise tooltip that explains its action.** — SwiftUI: `.help(_:)`; AppKit: `NSView.toolTip`
- [macOS] **Describe only the indicated control in its tooltip, not adjacent controls or an entire workflow.** — SwiftUI: `.help(_:)`
- [macOS] **Start tooltip copy with an action verb when possible, such as “Restore default settings.”**
- [macOS] Do not repeat the control’s visible or accessible name in its tooltip unless repetition adds information.
- [macOS] Keep tooltip text to about 60–75 characters at most, allowing for localization.
- [macOS] Use a sentence fragment and omit articles when that makes a tooltip shorter and clearer.
- [macOS] Simplify the interface instead of writing a long tooltip when a control cannot be described briefly.
- [macOS] Write tooltip text in sentence case and omit terminal punctuation for fragments; apply punctuation consistently to complete sentences.
- [macOS] Change tooltip text with control state when a context-sensitive description is more accurate. — SwiftUI: conditional `.help(_:)`
- [macOS] Use the Help menu or a contextual Help link for durable documentation that is too extensive for a tooltip. — SwiftUI: `HelpLink`; AppKit: `NSHelpManager`

## [Onboarding](https://developer.apple.com/design/human-interface-guidelines/onboarding)

- [all] Make the interface understandable through use before adding onboarding.
- [all] Start onboarding only after launch completes; do not make onboarding part of the launch experience.
- [all] Keep onboarding fast, engaging, and optional.
- [all] Teach by letting people safely perform the actual action instead of only reading or watching instructions.
- [all] Prefer multiple context-specific tips near the relevant interface over one monolithic onboarding flow. — TipKit: `TipView`, `popoverTip(_:)`
- [all] If prerequisite onboarding is unavoidable, keep it brief and do not require memorizing many concepts.
- [all] Make a separate tutorial skippable; after it is skipped, do not show it automatically on later launches.
- [all] Keep a skipped tutorial easy to find later in Help, account, or Settings.
- [all] Teach only the app’s experience; do not teach use of the operating system or device.
- [all] Show a splash screen only when necessary, communicate one succinct idea, and remove it as soon as it can be absorbed.
- [all] Package enough essential content to let people use or skip onboarding without waiting for a large download.
- [all] Keep licensing terms out of onboarding unless they cannot be handled before download; if unavoidable, integrate them without disrupting the flow.
- [all] Postpone nonessential setup and customization by supplying useful defaults.
- [all] Put an essential permission request in onboarding only when the app cannot function without it and the flow clearly explains its purpose.
- [all] Otherwise, request permission only when the person first invokes the feature that needs it.
- [all] Let people experience the app before requesting a rating or purchase.

## [Charts](https://developer.apple.com/design/human-interface-guidelines/charts)

- [all] **Use a chart only to highlight key information that helps people gain insight or make a decision.** — Swift Charts: `Chart`
- [all] Choose mark types according to the data relationship: bars for category/proportion comparisons or summed intervals, lines for change and trends over time, and points for individual values, relationships, outliers, and clusters. — Swift Charts: `BarMark`, `LineMark`, `PointMark`
- [all] Combine mark types only when the combination clarifies both overall trend and individual values. — Swift Charts: multiple marks in `Chart`
- [all] Map data to position, height, color, or other visual attributes with a scale whose meaning can be explained. — Swift Charts: `.chartXScale`, `.chartYScale`, `.chartForegroundStyleScale`
- [all] Provide axes, ticks, grid lines, labels, titles, subtitles, annotations, and legends only as needed to interpret the marks. — Swift Charts: `AxisMarks`, `AxisTick`, `AxisGridLine`, `AxisValueLabel`, `.chartLegend`, `Annotation`
- [all] Use a fixed axis range when meaningful bounds apply to all values; use a dynamic range when possible values vary widely and marks need the plot area.
- [all] Base the lower bound on both mark type and meaning; normally start bar magnitudes at zero, but do not force zero when it obscures meaningful variation in a nonbar measurement.
- [all] Use familiar tick sequences such as 0, 5, 10 rather than mathematically regular but unfamiliar sequences such as 1, 6, 11.
- [all] Balance grid-line and label density so context remains readable without competing with the data.
- [all] Use fewer and lighter grid lines when direct inspection already reveals precise values.
- [all] **Give each engineering chart an information-rich title and labels that state its purpose before a person examines the data.** — Swift Charts: `.accessibilityLabel`, `.chartXAxisLabel`, `.chartYAxisLabel`
- [all] **State the chart’s main measurement or verification conclusion in text so critical meaning never depends on visual inspection.**
- [all] Keep data marks visually primary and descriptions and axes secondary within a consistent hierarchy.
- [all] Maximize plot width in compact layouts and shorten vertical-axis labels without sacrificing clarity.
- [all] Put units in the chart title or another clear location when doing so shortens axis labels.
- [all] **Make every chart fully accessible to VoiceOver and other assistive technologies.** — Swift Charts accessibility; Accessibility: Audio Graphs
- [all] **Do not require interaction to reveal a critical engineering result, failure, threshold, or measurement.**
- [all] Allow optional interaction to inspect additional values when it improves understanding. — Swift Charts: `.chartOverlay`, `ChartProxy`
- [all] Expand chart hit targets to the whole plot area when individual marks are too small to target comfortably.
- [all] Make interactive chart navigation logical and predictable with keyboard commands, Full Keyboard Access, and Switch Control. — SwiftUI: `.accessibilityRespondsToUserInteraction(_:)`, focus APIs
- [all] For very large datasets, move accessibility focus among meaningful subsets rather than forcing traversal of every value.
- [all] Highlight mark or axis changes visually and through accessibility notifications; do not depend on animation alone. — AppKit: `NSAccessibility.Notification`
- [all] Align the chart with surrounding interface edges; move a Y axis or its labels only when it produces a cleaner association.
- [all] Never use color as the only distinction between series, statuses, or essential results; add shapes, patterns, labels, or other redundant encoding.
- [all] Add visible separation between contiguous colored areas, including stacked bars.
- [all] Use Swift Charts’ default accessibility elements and Audio Graph implementation as a baseline, then verify that they communicate the chart’s purpose. — Swift Charts; Accessibility: Audio Graphs
- [all] Supply an Audio Graph title and descriptive summary; if Audio Graphs are not used, provide a textual overview naming chart type, each axis, and upper and lower bounds.
- [all] Give each important or interactive chart element its own accessibility label unless a grouped summary better matches the chart’s purpose and density.
- [all] Use one high-level accessibility label only for a small noninteractive chart whose action opens a detailed version.
- [all] Match accessibility grouping to purpose: summarize ranges when overall terrain or trend matters, and label individual marks when exact per-period values matter.
- [all] Include enough context with each accessible value to identify its date, location, category, or test condition without repeating context supplied elsewhere.
- [all] Use actual values in accessibility descriptions; do not substitute subjective terms such as “rapidly,” “gradually,” or “almost.”
- [all] Spell out ambiguous dates, units, and abbreviations in accessibility descriptions, such as “June 6” and “60 meters.”
- [all] Describe what a series represents rather than the color or shape used to draw it.
- [all] Refer to axes in a consistent order throughout the app.
- [all] Hide visible axis and tick labels from assistive technologies when Audio Graphs and mark labels already communicate their values and trends.

## [Printing](https://developer.apple.com/design/human-interface-guidelines/printing)

- [macOS] Put Print in the File menu and support the standard command; make a toolbar Print item optional rather than mandatory. — SwiftUI: `CommandGroup`; AppKit: `NSDocument.printDocument(_:)`
- [macOS] Disable Print when there is no printable content or no printer is available; disable or hide any custom Print control in the same state.
- [all] Present only printer-supported options that are relevant to the document, such as range, copies, and duplex, through the system print interface.
- [macOS] Add an app-specific print-panel category only for options the system does not already provide. — AppKit: `NSPrintPanel`, `NSPrintPanelAccessorizing`
- [macOS] Give a custom print category a unique, recognizable name such as the app name.
- [macOS] Use a page setup dialog for rarely changed document-specific page size, orientation, and scaling settings. — AppKit: `NSPageLayout`; `NSDocument.runModalPageLayout(with:delegate:didRun:contextInfo:)`
- [macOS] Do not duplicate system print features such as orientation or reverse order.
- [macOS] Make dependencies among print options explicit by disabling an option when another selection makes it unavailable.
- [macOS] Hide advanced print features behind a disclosure control labeled “Advanced Options.”
- [macOS] Preview a print setting’s effect when a thumbnail or equivalent preview improves comprehension.
- [macOS] Persist modified print settings at least until the document closes, and consider storing them in the document. — AppKit: `NSDocument.printInfo`

## [Managing notifications](https://developer.apple.com/design/human-interface-guidelines/managing-notifications)

- [all] Obtain system permission before sending any notification. — User Notifications: `UNUserNotificationCenter.requestAuthorization(options:completionHandler:)`
- [all] Let the system and the person’s Settings control notification delivery and silence behavior.
- [all] Classify direct calls and messages as communication notifications by adopting SiriKit intents. — Intents: `INSendMessageIntent`; User Notifications: `UNNotificationContentProviding`
- [all] Assign every noncommunication notification one accurate system interruption level. — User Notifications: `UNNotificationInterruptionLevel`
- [all] Use Passive for information people can view at leisure, Active for ordinary timely information, Time Sensitive only for personally impactful information requiring immediate attention, and Critical only for urgent health or safety information.
- [all] Expect Passive and Active alerts to respect both scheduled delivery and Focus.
- [all] Expect Time Sensitive alerts to bypass scheduled delivery and Focus.
- [all] Expect Critical alerts to bypass scheduled delivery and Focus.
- [all] Treat notification content as available when it arrives even if Focus delays its alert.
- [all] Do not inflate urgency; assign the lowest interruption level that accurately represents the event.
- [all] Use Time Sensitive only for events happening now or within about one hour.
- [all] Obtain the required entitlement before sending a Critical notification.
- [all] Do not send marketing or promotional notifications unless the person explicitly opts in.
- [all] Never mark a marketing or promotional notification Time Sensitive.
- [all] Explain the categories of promotional information before opt-in and provide equally clear ways to accept or decline.
- [all] Provide in-app notification settings where people can change informational and marketing choices. — SwiftUI: `Settings`; User Notifications: `UNUserNotificationCenter`
- [all] Notify about completion of an important background task only when timely return or a next action is useful; do not notify for routine completion.

## [Pointing devices](https://developer.apple.com/design/human-interface-guidelines/pointing-devices)

- [all] Make mouse and trackpad gestures behave consistently with their system meanings.
- [macOS] Never redefine gestures for Mission Control, the Dock, spaces, app switching, or other systemwide actions.
- [all] Keep actions and outcomes consistent across pointer, keyboard, accessibility, and other supported input methods.
- [all] Let pointer movement reveal controls that automatically fade or minimize, and hide them again when the pointer leaves.
- [all] Keep modifier-key behavior identical across supported input methods, including Option-drag duplication.
- [macOS] Treat primary click as selection or activation and secondary click as a request for a contextual menu. — SwiftUI: `contextMenu`; AppKit: `NSMenu`
- [macOS] Support two-dimensional scrolling where content extends in those directions. — SwiftUI: `ScrollView`; AppKit: `NSScrollView`
- [macOS] Preserve Smart Zoom for zoomable documents and content.
- [macOS] Use Swipe Between Pages only for forward and backward navigation among individually displayed pages.
- [macOS] Preserve the system Swipe Between Full-Screen Apps gesture.
- [macOS] Support Lookup and Data Detectors on applicable selected content rather than consuming the force-click or three-finger tap.
- [macOS] Let the person’s Tap to Click preference work without app-specific handling.
- [macOS] Use Force Click for Quick Look, lookup, or genuinely pressure-sensitive controls; do not assign an unrelated primary action.
- [macOS] Use two-finger pinch for zoom and two-finger rotation for rotating appropriate content.
- [macOS] Preserve Notification Center, App Exposé, Launchpad, and Show Desktop gestures.
- [macOS] Use the arrow pointer for ordinary selection and interaction. — AppKit: `NSCursor.arrow`
- [macOS] Use the closed-hand pointer only while dragging to reposition the displayed content. — AppKit: `NSCursor.closedHand`
- [macOS] Use the contextual-menu pointer only to indicate a contextual menu, generally while Control is held. — AppKit: `NSCursor.contextualMenu`
- [macOS] Use the crosshair pointer only for precise rectangular selection. — AppKit: `NSCursor.crosshair`
- [macOS] Use the disappearing-item pointer only when dropping removes the dragged representation without affecting any referenced original. — AppKit: `NSCursor.disappearingItem`
- [macOS] Use the drag-copy pointer when a drop duplicates rather than moves, including Option-drag. — AppKit: `NSCursor.dragCopy`
- [macOS] Use the drag-link pointer when a drop creates an alias or link while leaving the original unmoved. — AppKit: `NSCursor.dragLink`
- [macOS] Use the horizontal or vertical I-beam only where text selection and insertion are possible in that layout. — AppKit: `NSCursor.iBeam`, `NSCursor.iBeamCursorForVerticalLayout`
- [macOS] Use the open-hand pointer only where dragging can reposition displayed content. — AppKit: `NSCursor.openHand`
- [macOS] Use the operation-not-allowed pointer when the current destination cannot accept the dragged item. — AppKit: `NSCursor.operationNotAllowed`
- [macOS] Use the pointing-hand pointer for a URL or link to another webpage, document, or item. — AppKit: `NSCursor.pointingHand`
- [macOS] Use directional resize pointers only for the direction in which the window, view, or element can actually resize or move. — AppKit: `NSCursor.resizeDown`, `.resizeLeft`, `.resizeLeftRight`, `.resizeRight`, `.resizeUp`, `.resizeUpDown`
- [macOS] Provide useful measurement annotations such as X/Y coordinates or dimensions while the pointer is over technical drawing or graphing content; do not put instructional prose in the pointer.
- [macOS] Keep custom pointer shapes simple, semantically useful, and consistent; do not add decorative pointer effects.

## [Collaboration and sharing](https://developer.apple.com/design/human-interface-guidelines/collaboration-and-sharing)

- [all] Use the system share interface to let people share or begin collaboration. — SwiftUI: `ShareLink`
- [all] Put Share in a convenient, prominent location such as a toolbar.
- [all] Support universal links when collaboration uses custom infrastructure so shared activity can open the relevant app view. — Xcode associated domains; universal links
- [all] Customize the share interface only to expose file-sharing methods the app actually supports.
- [all] Offer both a collaboration object and file or plain-text representation when “Send Copy” must be available from custom collaboration infrastructure.
- [all] Summarize sharing permissions in short phrases that state who can access content and what they can do.
- [all] Keep collaboration choices few, simple, and grouped for at-a-glance comprehension.
- [all] Let people specify access audience, edit versus read-only permission, and whether collaborators may add participants when the model supports those choices.
- [all] Show the system Collaboration button as soon as collaboration starts and place it beside Share when possible.
- [all] Add custom collaboration-popover actions only when essential to the active collaboration task.
- [all] Keep collaborator communication controls, essential custom actions, and shared-file management clearly separated.
- [all] Rename “Manage Shared File” only when a more specific title improves understanding of the management view.
- [all] Post collaboration events to Messages only for meaningful content changes, membership changes, or mentions, and include a universal link to the relevant app view. — Shared with You: `SWHighlightEvent`

## [Privacy](https://developer.apple.com/design/human-interface-guidelines/privacy)

- [all] Declare accurate privacy practices and every category of collected privacy-relevant data in App Store Connect.
- [all] Request only the data and resources a currently used feature actually needs, with the narrowest available permission.
- [all] Explain exactly how collected data is used and honor system privacy features and tracking choices.
- [all] Process data on the device whenever possible instead of sending it to a server.
- [all] Use system privacy protections, encryption, and key management rather than custom substitutes.
- [all] Request permission before accessing personal data, user-generated content, protected resources, camera, microphone, or advertising identifiers.
- [all] Supply an accurate purpose string for each protected capability so the system permission alert and Privacy Settings can explain the request. — app `Info.plist` usage-description keys
- [all] Delay each permission request until the person invokes the feature that needs it.
- [all] Request permission at launch only when the app cannot function without the protected data or resource and the need is obvious.
- [all] Write each purpose string as a brief, complete, specific active-voice sentence in sentence case with a final period.
- [all] State both how and why the app uses the requested resource; do not use vague claims such as “for a better experience.”
- [all] Do not use an imperative purpose string that merely tells the person to enable access.
- [all] Rely on the current feature context to explain a permission request whenever it is sufficient.
- [all] Show a pre-alert explanation only when essential details cannot be understood from context.
- [all] Put exactly one button in a pre-alert, label it “Continue,” “Next,” or an equivalent transition, and make it open the system alert.
- [all] Do not label a pre-alert button “Allow” or make it imitate the system alert’s permission choice.
- [all] Do not add Cancel, Close, or any path that dismisses a pre-alert without opening the system alert.
- [all] Display the App Tracking Transparency alert before collecting any tracking data. — App Tracking Transparency: `ATTrackingManager.requestTrackingAuthorization(completionHandler:)`
- [all] Never precede a tracking alert with incentives, an imitation request, an image of the alert, an annotation pointing to an alert choice, or any interface intended to manipulate consent.
- [all] Prefer passkeys over passwords; when passwords remain necessary, add two-factor authentication. — Authentication Services: passkeys
- [all] Use Touch ID or another available system biometric to protect access to an app that remains signed in. — Local Authentication: `LAContext`
- [all] Store sensitive information in Keychain Services. — Security: Keychain Services
- [all] Never store passwords or other secrets in plaintext files, even when file permissions restrict access.
- [all] Do not invent a custom authentication scheme; use passkeys, Sign in with Apple, Password AutoFill, and other system authentication features.
- [macOS] Sign software distributed outside the Mac App Store with a valid Developer ID.
- [macOS] Enable App Sandbox and request only the entitlements the app needs; sandboxing is mandatory for Mac App Store distribution.
- [macOS] Never assume only one person is signed in or active because macOS supports fast user switching.

## Contradictions with pre-2025 practice

- [all] Prefer contextual, task-adjacent tips over a mandatory first-launch feature tour; do not treat a monolithic onboarding carousel as the default.
- [all] Hide toolbars and navigation controls in full screen only when content is primary, restore them through familiar interaction, and keep essential controls visible; do not equate full screen with permanently removing all chrome.
- [all] Treat autosave as the default and explicit Save as the exception; do not require routine manual saves when work can be preserved periodically and on close or app switching.
- [macOS] Use the system full-screen experience rather than custom borderless-window or display-mode implementations.
- [macOS] Keep app-wide, infrequently changed preferences in the Settings scene but keep task controls inline and document state in the document/File-menu model; do not use a Preferences window as a catch-all.
- [all] Make searchable content reachable from one clearly identified search location and expose current scope explicitly; do not scatter unlabeled local search fields through unrelated views.
