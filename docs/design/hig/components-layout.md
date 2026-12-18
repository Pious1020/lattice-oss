# Apple HIG rules — layout, navigation, and presentation components

Rules below are transcribed as implementation checks from the current Apple Human Interface Guidelines. Platform tags indicate applicability to this macOS app.

## [Windows](https://developer.apple.com/design/human-interface-guidelines/windows)

- [all] Use a primary window for the app’s main navigation, content, and associated actions. (`WindowGroup`, `NSWindow`)
- [all] Use an auxiliary window only for a specific task or app area; keep it dedicated to that experience, omit navigation to unrelated app areas, and provide a way to close it when the task finishes. (`OpenWindowAction`, `NSWindow`)
- [all] Make windows adapt fluidly to different sizes so multitasking and multiwindow workflows remain usable. (`WindowGroup`, `NSWindow`)
- [macOS] Preserve standard system resizing behavior; do not infer a numeric macOS minimum window size or a restoration policy from this page, because the current Windows HIG specifies neither. (`NSWindow`)
- [all] Open content in a separate window when doing so helps people multitask or preserve context; do not make new-window presentation the default without a task-specific reason. (`OpenWindowAction`)
- [all] Let people choose to open suitable content in a new window from a context-menu command or the File menu. (`OpenWindowAction`)
- [all] Use system-provided window frames and controls; do not create or imitate custom window chrome. (`NSWindow`)
- [all] Call every user-facing app window a “window,” not a “scene.”
- [macOS] Preserve the system-defined appearances of main, key, and inactive windows, including active control color and inactive-window vibrancy behavior; update every custom implementation when window state changes. (`NSWindow`)
- [macOS] Keep critical information and actions out of a bottom bar because the bottom edge can be moved offscreen.
- [macOS] If a bottom bar is unavoidable, limit it to a small amount of information directly related to the window contents or current selection.
- [macOS] Put persistent supplementary information in an inspector on the trailing side of a split view instead of in a bottom bar. (`NavigationSplitView`, `NSSplitViewController`, `.inspector()`)

## [Sidebars](https://developer.apple.com/design/human-interface-guidelines/sidebars)

- [all] Place a navigation sidebar on the leading side of the view and use it for app areas or top-level content collections. (`NavigationSplitView`, `ListStyle.sidebar`, `NSSplitViewController`)
- [all] Let people customize which sidebar areas appear and the order in which they appear when those choices can reflect personal priorities.
- [all] Use disclosure controls to compact extensive sidebar content into manageable groups. (`DisclosureGroup`, `OutlineGroup`)
- [all] Use familiar SF Symbols for sidebar items; if no suitable symbol exists, create a custom symbol instead of using a bitmap image.
- [all] Let people hide and show the sidebar with familiar platform interactions, and do not hide it by default.
- [all] Show no more than two hierarchy levels in a sidebar; use a split view with an intermediate content list for deeper hierarchies. (`NavigationSplitView`, `NSSplitViewController`)
- [all] Give each sidebar group a succinct, descriptive label and omit unnecessary words.
- [all] Extend visually rich content beneath a sidebar that floats in the Liquid Glass layer by allowing horizontal scrolling or by mirroring adjacent content with a background extension effect. (`View.backgroundExtensionEffect()`)
- [all] Use the app accent color for sidebar icons by default, and use fixed icon colors only sparingly when color clarifies meaning or draws justified attention.
- [macOS] Respect the system accent color the person selected for sidebar icons; do not hard-code an app color over that choice.
- [macOS] Let the system’s small, medium, or large sidebar setting determine row height, text size, and glyph size; do not hard-code a single sidebar density.
- [macOS] Consider automatically hiding and revealing the sidebar as its window crosses widths where the sidebar no longer fits comfortably. (`NSSplitViewController`)
- [macOS] Keep critical information and actions away from the bottom edge of a sidebar because the window can be moved so that edge is hidden.
- [macOS] Provide Show Sidebar and Hide Sidebar commands in the View menu, and provide an obvious show/hide control where appropriate. (`NSSplitViewController`)

## [Split views](https://developer.apple.com/design/human-interface-guidelines/split-views)

- [all] Use adjacent split-view panes to expose multiple levels of hierarchy or supplementary functionality without replacing the current context. (`NavigationSplitView`, `NSSplitViewController`)
- [all] Make selection in a primary pane display its content in the secondary pane, and reserve a tertiary pane for additional content belonging to the secondary selection. (`NavigationSplitView`)
- [all] Persistently highlight the current selection in every pane that leads to the detail view.
- [all] Support drag and drop between panes when moving content across hierarchy levels is useful.
- [macOS] Arrange panes vertically, horizontally, or in both directions according to the content relationship. (`VSplitView`, `HSplitView`, `NSSplitViewController`)
- [macOS] Set reasonable minimum and maximum sizes for every pane and keep each divider visible and usable at the limits. (`NSSplitViewController`)
- [macOS] Let people hide panes when doing so reduces distraction or creates useful editing space.
- [macOS] Provide toolbar buttons, menu commands, and keyboard shortcuts to reveal hidden panes.
- [macOS] Use the 1-point thin divider by default; use a thicker divider only when strong linear content makes the thin divider difficult to distinguish. (`NSSplitView.DividerStyle`)

## [Toolbars](https://developer.apple.com/design/human-interface-guidelines/toolbars)

- [all] Put only frequently used commands, controls, navigation, search, and the current-view title in a toolbar. (`.toolbar`, `NSToolbar`)
- [all] Choose toolbar items deliberately so every item remains distinguishable and easy to activate.
- [all] Decide which center-area items may move into overflow as width decreases; do not add a custom overflow control because the system supplies it on macOS. (`NSToolbar`)
- [all] Put lower-priority actions in a More menu, but keep actions directly in the toolbar when they fit without overcrowding.
- [all] Reduce custom toolbar backgrounds and tinted controls; let the content layer determine Liquid Glass color and appearance. (`ScrollEdgeEffectStyle`, `NSScrollEdgeEffectStyle`)
- [all] Use a scroll edge effect only when scrolling content needs visual separation from the toolbar, and test legibility if using the soft style instead of the default automatic style. (`ScrollEdgeEffectStyle`, `NSScrollEdgeEffectStyle`)
- [all] Avoid toolbar-label colors that resemble the content-layer background; use the default monochromatic control appearance over bright or colorful content.
- [all] Use standard toolbar buttons, text fields, headers, and footers so their corner radii remain concentric with the bar; give custom components the same concentric alignment.
- [all] Hide a toolbar temporarily only for a contextually appropriate distraction-free experience, and provide a reliable way to restore it.
- [all] Give each window a useful title that identifies its location or content, and leave the title area empty only when a title is genuinely redundant.
- [all] Do not use the app name as a window title.
- [all] Keep window titles concise—prefer a word or short phrase under 15 characters.
- [all] Use the standard Back control to retrace the information hierarchy and the standard Close control to close a modal view; use standard symbols rather than “Back” or “Close” text.
- [all] If a Back or Close control must be custom, match the standard control’s appearance, behavior, and use throughout the app.
- [all] Prioritize toolbar actions that support the main and most frequent tasks or the highest-level objects.
- [all] Make every toolbar control’s meaning clear; prefer a simple recognizable symbol and use text only when no symbol communicates the action well.
- [all] Prefer system-provided symbols without enclosing borders; rely on the system for hover, selection, coloring, and vibrancy states.
- [all] Mark at most one key action with the prominent style and place it on the trailing side of the toolbar. (`.toolbar(placement:)`)
- [all] Put previous-document navigation and the sidebar show/hide control at the far leading edge, followed by the view title and any document menu. (`ToolbarItemPlacement.navigation`, `.toolbar(placement:)`)
- [all] Keep leading-edge toolbar items noncustomizable so navigation and sidebar access remain available.
- [all] Put common useful customizable controls in the center area and allow the system to move them into overflow as the window narrows. (`NSToolbar`)
- [all] Put always-available controls, nearby-inspector buttons, optional search, More, and any primary action at the trailing edge. (`.inspector()`, `.toolbar(placement:)`)
- [all] Keep trailing-edge toolbar items visible at every supported window width.
- [all] Group toolbar items by function and frequency of use.
- [all] Put navigation controls and critical actions such as Done, Close, or Save in dedicated visually distinct groups.
- [all] Keep toolbar grouping and placement consistent across platforms.
- [all] Use no more than three toolbar groups.
- [all] Separate text-labeled actions from symbol-only actions, and separate adjacent text buttons so their titles cannot read as one phrase.
- [macOS] Place the toolbar in the top window frame, below or integrated with the title bar, and use unbezeled toolbar items. (`NSToolbar`)
- [macOS] Expose every toolbar command in the menu bar because people can customize or hide the toolbar; do not assume every menu command also needs a toolbar item. (`NSToolbar`)
- [macOS] Offer toolbar customization when the app has many controls, advanced functionality, or long-running workflows. (`NSToolbar`)

## [Tab views](https://developer.apple.com/design/human-interface-guidelines/tab-views)

- [all] Use a tab view only for closely related, mutually exclusive panes of content. (`TabView`, `NSTabView`)
- [all] Make controls inside a tab affect content only in that same tab.
- [all] Label every tab with a noun or short noun phrase that predicts its contents, and use title-style capitalization.
- [all] Use a verb or short verb phrase as a tab label only when the content meaning requires it.
- [all] Use a tabbed control instead of a pop-up button for switching panes unless there are too many panes to fit as tabs.
- [all] Show no more than six tabs; use another selection control, such as a pop-up-button menu, when six or more choices are required.
- [macOS] Put the tabbed control on the top edge of the content area, or hide it only when the app switches panes programmatically. (`NSTabView`, `TabView`)
- [macOS] When the tab control is hidden, choose a borderless, bezeled, or line-bordered content area deliberately; use a solid or transparent appearance only with the borderless style. (`NSTabView`)
- [macOS] Inset a tab view with window-body margin on every side by default; extend it to window edges only for an intentional unusual layout.

## [Panels](https://developer.apple.com/design/human-interface-guidelines/panels)

- [macOS] Use a floating panel for quick access to supplementary controls, options, or information related to the active window or current selection. (`NSPanel`)
- [macOS] Use a panel for an inspector that automatically updates when the current selection changes; use a regular information window when content must remain tied to the originally inspected item. (`NSPanel`, `.inspector()`)
- [macOS] Consider a split-view pane instead of a floating panel when the app layout can keep an inspector attached to the content. (`NavigationSplitView`, `NSSplitViewController`, `.inspector()`)
- [macOS] Prefer direct adjustment controls such as sliders and steppers in a panel; avoid workflows that require repeated text entry or selecting separate target items.
- [macOS] Give a movable panel a brief noun or noun-phrase title in title-style capitalization, such as “Inspector.”
- [macOS] Bring all open panels to the front when the app becomes active, and hide them when the app becomes inactive. (`NSPanel`)
- [macOS] Keep panels out of the Window menu’s document list; put only commands for showing and hiding them in that menu.
- [macOS] Omit the panel minimize button unless the panel has an exceptional need to remain separately minimized. (`NSPanel`)
- [macOS] Refer to a panel by its title in menus and help; do not append “panel” in a menu command.
- [macOS] Prefer a standard panel over a HUD-style panel. (`NSPanel`)
- [macOS] Use a HUD only for media-oriented or immersive content where a standard panel would obscure essential content and only a small number of controls is needed. (`NSWindow.StyleMask.hudWindow`)
- [macOS] Keep a HUD’s style unchanged when entering or leaving full-screen mode. (`NSWindow.StyleMask.hudWindow`)
- [macOS] Use color sparingly in a HUD and reserve small areas of high-contrast color for important information.
- [macOS] Keep a HUD small enough not to obscure the content it adjusts or compete for attention.

## [Sheets](https://developer.apple.com/design/human-interface-guidelines/sheets)

- [all] Use a sheet to request specific information or present a simple task that must finish before returning to its parent view. (`View.sheet(item:onDismiss:content:)`, `NSViewController.presentAsSheet(_:)`)
- [macOS] Make every sheet modal to its parent view. (`NSViewController.presentAsSheet(_:)`)
- [all] Use Cancel or Close to dismiss without saving, Done to complete or explicitly save, and Back only to move to an earlier step or parent inside the sheet.
- [macOS] Use a separate window or full-screen mode instead of a sheet for a complex or prolonged flow such as document editing. (`NSWindow`)
- [all] Display only one sheet from the main interface at a time; close it before presenting another sheet.
- [all] Use a nonmodal panel instead of a sheet for supplementary controls that affect the main task. (`NSPanel`)
- [all] Pair Done with Cancel or Back so the sheet always offers a nonconfirming exit.
- [all] Do not show Cancel, Done, and Back together.
- [macOS] Present a sheet at a reasonable default size; make it resizable only when expanded content provides real value. (`NSViewController.presentAsSheet(_:)`)
- [macOS] Let people activate and interact with other app windows while a sheet remains attached to its parent.
- [macOS] Bring the sheet’s parent window forward when presenting the sheet, and also bring forward modeless document-related panels when the parent is a document window. (`NSWindow`, `NSPanel`)
- [macOS] Use a panel instead of a sheet for repeated input-and-observe workflows such as find and replace. (`NSPanel`)

## [Popovers](https://developer.apple.com/design/human-interface-guidelines/popovers)

- [all] Use a popover only for a small amount of information or a few related transient tasks. (`View.popover(isPresented:attachmentAnchor:arrowEdge:content:)`, `NSPopover`)
- [all] Prefer a popover over a persistent sidebar or panel when the content is needed only temporarily. (`NSPopover`)
- [all] Point the popover arrow as directly as possible at its trigger without covering the trigger or essential content. (`View.popover(isPresented:attachmentAnchor:arrowEdge:content:)`, `NSPopover`)
- [all] Size a popover only large enough for its content and allow the system to adjust it to fit the available interface.
- [all] Animate changes between compact and expanded popover sizes so the change does not look like a replacement popover.
- [all] Add Cancel and Done only when they clarify whether changes are discarded or saved; otherwise let outside clicks or item selection close the popover.
- [all] Autosave work when a nonmodal popover closes from an outside click, and discard only after an explicit Cancel action.
- [all] Let one click close the current popover and open another when several controls can trigger popovers.
- [all] Show only one popover at a time; never cascade or nest popovers, and close the current one before opening another.
- [all] Present nothing above a popover except an alert.
- [all] Describe the task rather than calling the component a “popover” in help text.
- [all] Use an alert, not a popover, for warnings. (`NSAlert`)
- [macOS] Consider making a popover detachable when people benefit from keeping it visible while interacting with other content. (`NSPopover`, `NSPanel`)
- [macOS] Convert a detached popover into a separate panel and keep its appearance close to the original popover. (`NSPopover`, `NSPanel`)

## [Alerts](https://developer.apple.com/design/human-interface-guidelines/alerts)

- [all] Use an alert only for critical information that requires immediate attention and offers useful actions. (`View.alert`, `NSAlert`)
- [all] Do not alert merely to present information with no action.
- [all] Do not alert for common actions that can be undone, including destructive actions whose result is recoverable.
- [all] Do not show an alert at app startup; surface startup information through cached content or a nonintrusive label.
- [all] Require a title in every alert, and include informative text only when it adds necessary value. (`NSAlert`)
- [all] Write a direct, specific alert title that states what happened, its context, and why; do not use vague titles such as “Error.”
- [all] Keep an alert title to at most two lines.
- [all] Use sentence-style capitalization and ending punctuation for a complete-sentence title; use title-style capitalization without punctuation for a fragment.
- [all] Write informative text as short complete sentences with sentence-style capitalization and appropriate punctuation.
- [all] Add a text field only when the alert must collect input required for the action. (`NSAlert`)
- [all] Use a neutral, approachable, direct tone without blaming people or masking severity.
- [all] Limit an alert to at most three buttons. (`NSAlert`)
- [all] Give each button a succinct one- or two-word verb or verb phrase describing its result, use title-style capitalization, and omit punctuation.
- [all] Use OK only for a purely informational alert, not for confirmation.
- [all] Label every action that cancels the alert “Cancel.”
- [all] Put the default or most likely button on the trailing side of a row or at the top of a stack; put Cancel on the leading side or at the bottom.
- [all] Never make Cancel the default button.
- [all] Apply destructive styling when the person did not deliberately initiate the destructive action; omit it when confirming a deliberately chosen action such as Empty Trash.
- [all] Include Cancel whenever an alert offers a destructive action.
- [all] Make a destructive action the default only when the person deliberately initiated that action.
- [all] Let Escape and Command-Period dismiss or cancel an alert on macOS. (`NSAlert`)
- [macOS] Let the system display the app icon in the alert, and supply an alternative icon only when it adds necessary meaning. (`NSAlert`)
- [macOS] Offer a suppression checkbox only for an alert people may reasonably choose not to see again. (`NSAlert`)
- [macOS] Use an accessory view only for necessary additional information. (`NSAlert.accessoryView`)
- [macOS] Use a Help button to open relevant help documentation when the alert needs supporting explanation. (`NSAlert`)
- [macOS] Reserve `exclamationmark.triangle` for real data-loss scenarios; do not use it for routine save or delete operations.

## [Scroll views](https://developer.apple.com/design/human-interface-guidelines/scroll-views)

- [all] Preserve system scrolling gestures and keyboard shortcuts; if scrolling is custom, preserve the elastic scroll-indicator behavior people expect. (`ScrollView`, `NSScrollView`)
- [all] Make overflow apparent even while scroll indicators are hidden, such as by showing partial content at the relevant edge.
- [all] Do not nest scroll views that move on the same axis; a horizontal scroll view inside a vertical one, or the reverse, is acceptable.
- [all] Use page-by-page scrolling when the content benefits from fixed movement, and choose a page size plus optional overlap that preserves context. (`PagingScrollTargetBehavior`)
- [all] Scroll automatically when selection, insertion, pointer-edge selection, or a pending action moves the relevant content out of view, and move only far enough to restore context.
- [all] Set sensible minimum and maximum zoom scales whenever zoom is supported.
- [all] Use the automatic scroll edge effect by default to separate scrolling content from a top toolbar, text outside Liquid Glass controls, or pinned table headers. (`ScrollEdgeEffectStyle.automatic`, `NSScrollEdgeEffectStyle`)
- [all] If using a soft scroll edge effect, test control and text legibility over every expected content background. (`ScrollEdgeEffectStyle`, `NSScrollEdgeEffectStyle`)
- [all] Use a scroll edge effect only where content scrolls behind floating interface elements; do not use it as decoration or as a darkening overlay. (`ScrollEdgeEffectStyle`, `NSScrollEdgeEffectStyle`)
- [all] Apply at most one scroll edge effect to each view. (`ScrollEdgeEffectStyle`, `NSScrollEdgeEffectStyle`)
- [all] In a split view, give each pane its own scroll edge effect when needed and keep the effect heights aligned across panes. (`ScrollEdgeEffectStyle`, `NSScrollEdgeEffectStyle`)
- [macOS] Call scroll indicators “scroll bars” in macOS-facing text. (`NSScrollView`)
- [macOS] Use small or mini scroll bars when space is tight in a panel, and use that same control size throughout the panel. (`NSScrollView`)

## [Lists and tables](https://developer.apple.com/design/human-interface-guidelines/lists-and-tables)

- [all] Prefer a list or table for scannable text; use a collection instead when items vary substantially in size or contain many images. (`List`, `Table`, `NSTableView`, `NSCollectionView`)
- [all] Keep row text succinct; show a title in the row and reveal long content in a detail view.
- [all] Preserve useful beginnings and endings of clipped text with a centered ellipsis when a table becomes narrow.
- [all] Give every multicolumn table a descriptive noun or short noun-phrase heading in title-style capitalization without punctuation, and label a single-column table. (`Table`, `NSTableView`)
- [all] Allow editing, adding, deleting, or reordering when those operations make sense for the data.
- [all] Persistently highlight a navigation row while it drives a detail view.
- [all] For a state-changing option row, highlight the row briefly and then show a persistent state indicator such as a checkmark.
- [all] Choose a list or table style that matches the data and platform. (`ListStyle`, `NSTableView`)
- [all] Choose a row style that fits the information, such as a small leading image followed by labels.
- [macOS] Let a column-heading click sort by that column, and reverse the direction when the active heading is clicked again. (`NSTableView`)
- [macOS] Let people resize table columns. (`NSTableView`)
- [macOS] Consider alternating row colors in a wide multicolumn table to make values easier to track across columns. (`NSTableView`)
- [macOS] Use an outline view rather than a table for hierarchical data so disclosure triangles expose nested levels. (`NSOutlineView`, `OutlineGroup`)

## [Outline views](https://developer.apple.com/design/human-interface-guidelines/outline-views)

- [macOS] Use an outline view for hierarchical data and a table for nonhierarchical data. (`NSOutlineView`, `OutlineGroup`)
- [macOS] Put hierarchy and disclosure triangles in the first column only; use other columns only for attributes of the hierarchical items. (`NSOutlineView`)
- [macOS] Give every multicolumn outline view descriptive column headings in title-style capitalization with no punctuation or trailing colons; label a single-column view through its surrounding context. (`NSOutlineView`)
- [macOS] Make useful columns sortable; sort the primary column independently at each hierarchy level and use secondary columns only as tie-breakers. (`NSOutlineView`)
- [macOS] Make a disclosure-triangle click expand only its container and an Option-click expand all descendants. (`NSOutlineView`)
- [macOS] Restore each person’s expansion and collapse choices when they return to the outline. (`NSOutlineView`)
- [macOS] Let people resize outline-view columns. (`NSOutlineView`)
- [macOS] Consider alternating row colors in a wide multicolumn outline view.
- [macOS] Use a centered ellipsis when truncation must preserve both ends of an item name.
- [macOS] Let a single click begin cell editing where editing is allowed, and reserve double-click for a distinct action such as opening the item.
- [macOS] Support row reordering, addition, and removal when useful.
- [macOS] Put a search field in the toolbar for a lengthy outline view.

## [Column views](https://developer.apple.com/design/human-interface-guidelines/column-views)

- [macOS] Use a column view for a deep hierarchy that people frequently traverse in both directions and that does not need table-style sorting. (`NSBrowser`)
- [macOS] Show the hierarchy root in the first column so people can return to the top by scrolling back to it. (`NSBrowser`)
- [macOS] Mark parent items with a triangle and show the selected parent’s children in the next column. (`NSBrowser`)
- [macOS] When the selected item has no children, use the next area for a preview and useful metadata instead of an empty child column. (`NSBrowser`)
- [macOS] Let people resize columns, especially when item names may exceed the default width. (`NSBrowser`)

## [Disclosure controls](https://developer.apple.com/design/human-interface-guidelines/disclosure-controls)

- [all] Hide advanced details behind disclosure until they become relevant, and keep the most frequently used controls above the disclosure hierarchy.
- [all] Label every disclosure triangle with a description of what it reveals or hides, such as “Advanced Options.” (`DisclosureGroup`, `NSButton.BezelStyle.disclosure`)
- [macOS] Point a disclosure triangle inward from the leading edge when collapsed and downward when expanded. (`NSButton.BezelStyle.disclosure`)
- [macOS] Make a disclosure-triangle click alternate the associated view or list between collapsed and expanded states. (`NSButton.BezelStyle.disclosure`)
- [macOS] Point a disclosure button downward while its content is hidden and upward while its content is visible. (`NSButton.BezelStyle.pushDisclosure`)
- [macOS] Place a disclosure button next to the specific control or content it reveals. (`NSButton.BezelStyle.pushDisclosure`)
- [macOS] Use no more than one disclosure button in a single view. (`NSButton.BezelStyle.pushDisclosure`)

## [Boxes](https://developer.apple.com/design/human-interface-guidelines/boxes)

- [all] Use a box only to create a visually distinct group of logically related information or controls. (`GroupBox`, `NSBox`)
- [all] Keep a box substantially smaller than its containing view so it continues to communicate grouping and does not crowd adjacent content.
- [all] Use padding and alignment—not nested boxes—to communicate subgroups inside a box.
- [all] Add a succinct introductory title when it clarifies the group or helps VoiceOver users predict its contents. (`GroupBox`, `NSBox`)
- [all] Write a box title as a brief descriptive phrase in sentence-style capitalization, with no ending punctuation except the colon used for a settings-pane box.
- [macOS] Put the box title above the box, matching the system default. (`NSBox`)

## [Labels](https://developer.apple.com/design/human-interface-guidelines/labels)

- [all] Use a label for a small amount of static text that people may read or copy but do not edit. (`Label`, `Text`, `NSTextField`)
- [all] Use a text field for editable short text and a text view for a large amount of text.
- [all] Prefer system fonts so labels retain platform consistency and accessibility scaling; if using a custom font or style, verify legibility at every supported size.
- [all] Use the primary system label color for primary information. (`NSColor.labelColor`)
- [all] Use the secondary system label color for subheadings or supplementary text. (`NSColor.secondaryLabelColor`)
- [all] Use the tertiary system label color for text describing unavailable items or behavior. (`NSColor.tertiaryLabelColor`)
- [all] Use the quaternary system label color only for watermark text. (`NSColor.quaternaryLabelColor`)
- [all] Make useful label text such as an error message, location, or IP address selectable and copyable when reuse is likely.
- [all] Use `Label` when the label needs a standard icon-and-title combination, and `Text` for read-only text without that semantic combination. (`Label`, `Text`)
- [macOS] Make a label’s `NSTextField` uneditable. (`NSTextField.isEditable`)

## [Collections](https://developer.apple.com/design/human-interface-guidelines/collections)

- [all] Use a collection for an ordered, highly visual set of content, especially image-based content. (`NSCollectionView`)
- [all] Use the standard row or grid layout whenever possible; create a custom layout only when the content requires it and the result remains understandable. (`NSCollectionView`)
- [all] Use a table instead of a collection for primarily textual content. (`NSTableView`)
- [all] Make every item easy to reach and select, with enough padding to keep hover and focus effects visible and prevent overlap.
- [all] Preserve standard select, edit, and scroll interactions, and add custom gestures only when the app requires additional actions.
- [all] Animate item insertion, deletion, and reordering to provide clear feedback, using standard collection animations where possible. (`NSCollectionView`)

## [Modality](https://developer.apple.com/design/human-interface-guidelines/modality)

- [all] Present content modally only when preventing parent-view interaction provides a clear benefit such as critical acknowledgment, confirmation, focused work, or immersion. (`View` presentation APIs, AppKit modal windows and panels)
- [all] Keep every modal task simple, short, and streamlined.
- [all] Do not build a deep view hierarchy inside a modal; if subviews are unavoidable, provide one clear path through them and avoid controls that can be mistaken for dismissal.
- [all] Use full-screen modality for temporary media experiences, camera views, in-depth content, or distinct multistep editing tasks. (`NSWindow` full-screen APIs)
- [all] Provide an obvious dismiss button in the main content of a macOS modal. (AppKit modal windows and panels)
- [all] Before dismissing a modal that contains unsaved work, explain the potential loss and provide resolution choices.
- [all] Give a modal a clear task title and concise descriptive guidance so people can identify the suspended task and their current context.
- [all] Dismiss the current modal before presenting another; allow only an alert above another modal, and never show more than one alert at once. (`NSAlert`)
- [macOS] Choose an alert for critical information, a sheet for a short task attached to a parent, a popover for transient content tied to a trigger, a panel for repeatedly used supplementary controls, and a separate window for a distinct task. (`NSAlert`, `NSViewController.presentAsSheet(_:)`, `NSPopover`, `NSPanel`, `NSWindow`)

## Contradictions with pre-2025 practice

- [all] Extend visually rich content underneath a floating Liquid Glass sidebar instead of stopping the content background at the sidebar boundary; use horizontal continuation or `View.backgroundExtensionEffect()` (new June 2025 guidance).
- [all] Treat the sidebar as part of the Liquid Glass layer above content, not as an opaque column that owns a separate flat background.
- [all] Reduce custom toolbar backgrounds and tinting instead of painting a fixed opaque toolbar surface; let the content layer inform Liquid Glass and add `ScrollEdgeEffectStyle` only when separation is needed (updated December 2025).
- [all] Prefer unbordered system symbols in toolbars instead of enclosing toolbar icons in manually drawn circles or button borders; the system supplies hover and selection states (new June 2025 guidance).
- [all] Organize toolbar items into at most three stable functional groups with leading navigation, customizable center content, and always-visible trailing actions instead of treating the toolbar as one freely arranged strip (new June 2025 guidance).
- [all] Put the single prominent primary action on the trailing side instead of tinting several competing toolbar controls.
- [all] Let the system create toolbar overflow rather than adding a custom overflow button or designing the default window size so controls already overflow.
- [all] Use automatic scroll edge effects for functional separation where content moves behind floating controls instead of adding decorative gradients, opaque overlays, or shadows (`ScrollEdgeEffectStyle.automatic`, `NSScrollEdgeEffectStyle`; added July 2025 and updated June 2026).
- [all] Apply no more than one scroll edge effect per view and align effects across split-view panes instead of stacking multiple edge treatments.
- [macOS] Respect the person’s selected system accent color in sidebar icons instead of forcing a fixed app tint; reserve fixed colors for sparse semantic emphasis (updated June 2026).
- [all] Keep the sidebar discoverable by leaving it visible by default, while still providing familiar hide/show controls; do not default to a collapsed sidebar merely to maximize content space.
- [macOS] Put inspector access and other always-available actions at the trailing edge of the toolbar, and place persistent secondary detail in a trailing inspector or split-view pane rather than a bottom status/action bar. (`.inspector()`, `NavigationSplitView`, `NSSplitViewController`)
- [all] Treat scroll edge effects as nondecorative separation—not as content-darkening overlays—even when older custom chrome used gradients or shadows for that purpose.
- [all] Keep toolbar command equivalents in the macOS menu bar even when the toolbar is visible, because toolbar customization and hiding make toolbar-only commands inaccessible. (`NSToolbar`)
- [all] Restore temporarily hidden toolbars through a reliable, familiar action instead of allowing distraction-free or full-screen modes to strand toolbar commands.
