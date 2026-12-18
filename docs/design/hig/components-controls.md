# Apple HIG rules: menus, actions, selection, and input

These rules are transcribed as checkable requirements from Apple’s current Human Interface Guidelines pages. Platform tags identify rules that apply to macOS specifically or across all Apple platforms relevant to a Mac implementation.

## [The menu bar](https://developer.apple.com/design/human-interface-guidelines/the-menu-bar)

### Required menu structure

- [macOS] Provide the standard menu-bar menus in this order: *AppName*, File, Edit, Format, View, app-specific menus, Window, Help. — SwiftUI: `Scene.commands`, `CommandGroup`, `CommandMenu`; AppKit: `NSMenu`, `NSMenuItem`
- [macOS] Let the system own the Apple menu at the leading edge; never modify or remove it. — AppKit: `NSApplication.mainMenu`
- [macOS] Keep the system-defined menus and their standard ordering even when the app uses only a subset of their commands. — SwiftUI: `CommandGroup`; AppKit: `NSMenu`
- [macOS] Keep the menu bar as the complete discoverable command surface: list app-specific commands there even when the same commands also appear in the window UI. — SwiftUI: `CommandMenu`, `CommandGroup`
- [macOS] Keep every normal menu-bar item visible; disable an unavailable command instead of hiding it. — SwiftUI: `.disabled(_:)`; AppKit: `NSMenuItem.isEnabled`
- [macOS] Use the system’s familiar icon for common actions such as Copy, Share, and Delete wherever those actions appear. — SwiftUI: `Label`, `Menu`; AppKit: `NSMenuItem.image`
- [macOS] Implement the standard keyboard shortcut for every standard command the app includes. — SwiftUI: `.keyboardShortcut(_:)`; AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Define a custom shortcut only when necessary and never by changing the meaning of a standard shortcut that remains relevant. — SwiftUI: `KeyboardShortcut`; AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Keep menu titles short and prefer one word; apply title-style capitalization when a title requires multiple words. — SwiftUI: `CommandMenu`; AppKit: `NSMenu.title`

### App menu

- [macOS] Title the app menu with a short form of the app name and let the system display that name in bold while the app is active. — AppKit: `NSApplication.mainMenu`
- [macOS] Order the app menu as About *AppName*; Settings…; optional app-wide configuration commands; Services; Hide *AppName*; Hide Others; Show All; Quit *AppName*. — SwiftUI: `CommandGroup`; AppKit: `NSMenuItem`
- [macOS] Put About *AppName* first, keep its app name at 16 characters or fewer, omit a version number from its title, and place a separator after it. — AppKit: `NSMenuItem.separator()`
- [macOS] Use Settings… only for app-level settings, not document-specific settings. — SwiftUI: `Settings`, `SettingsLink`; AppKit: `NSWindow`
- [macOS] Put custom app-wide configuration commands after Settings… in the same group. — SwiftUI: `CommandGroup(after:)`
- [macOS] Include the system Services submenu when services apply to the current context. — AppKit: `NSApplication.servicesMenu`
- [macOS] Use the same short app name in About, Hide, and Quit titles. — AppKit: `NSMenuItem.title`
- [macOS] Make Option change Quit *AppName* to Quit and Keep Windows. — AppKit: `NSMenuItem.isAlternate`

### File menu

- [macOS] Use the File menu for commands that manage files or documents; rename or remove it only if the app handles no file-like items. — SwiftUI: `CommandGroup`; AppKit: `NSMenu`
- [macOS] Order applicable File commands as New *Item*; Open; Open Recent; Close/Close Tab/Close File; Save/Save All; Duplicate; Rename…; Move To…; Export As…; Revert To; Page Setup…; Print…. — SwiftUI: `CommandGroup`; AppKit: `NSMenuItem`
- [macOS] Name New with the object the app creates, such as New Project or New Window. — `NSMenuItem.title`
- [macOS] Add an ellipsis to Open only when it first presents an interface that requires a choice. — `NSMenuItem.title`
- [macOS] In Open Recent, show recognizable document names rather than paths, sort most recently opened first, and provide Clear Menu. — `NSDocumentController`
- [macOS] Make Option change Close to Close All, Close Tab to Close Other Tabs, and use Close Tab in a tab-based window. — `NSMenuItem.isAlternate`
- [macOS] Consider a separate Close Window command in a tab-based window and a Close File command when one file can have multiple windows. — AppKit: `NSWindow`, `NSDocument`
- [macOS] Autosave periodically so people do not have to invoke Save repeatedly; for a new document, request its name and location. — AppKit: `NSDocument`
- [macOS] Put file-format choices in a pop-up menu in the Save sheet when the app can save in multiple formats. — AppKit: `NSSavePanel`, `NSPopUpButton`
- [macOS] Provide Save All when the app can save multiple open documents together. — AppKit: `NSDocumentController`
- [macOS] Prefer Duplicate over Save As, Export, Copy To, or Save To when creating a related copy; make Option change Duplicate to Save As. — `NSMenuItem.isAlternate`
- [macOS] Use Export As… only to export content in a format the app does not normally handle; leave the source document open and do not automatically open the exported file. — AppKit: `NSSavePanel`
- [macOS] Provide Revert To as a submenu of autosaved versions and replace the current document only after a version is chosen. — AppKit: `NSDocument`
- [macOS] Include Page Setup… only for document-specific print parameters; keep global or frequently changed print parameters in Print…. — AppKit: `NSPageLayout`, `NSPrintPanel`
- [macOS] Use Print… to open the standard Print panel. — AppKit: `NSPrintPanel`

### Edit menu

- [macOS] Provide an Edit menu even in a nondocument app when the app contains editable or selectable content. — SwiftUI: `CommandGroup`; AppKit: `NSMenu`
- [macOS] Put Find commands in Edit when they search the current document or text container; put them in File when they search files or other objects. — SwiftUI: `CommandGroup`; AppKit: `NSMenuItem`
- [macOS] Order applicable Edit commands as Undo, Redo, Cut, Copy, Paste, Paste and Match Style, Delete, Select All, Find, Spelling and Grammar, Substitutions, Transformations, Speech, Start Dictation, Emoji & Symbols. — AppKit: `NSMenuItem`
- [macOS] Change Undo and Redo labels to name the operation, such as Undo Typing or Redo Paste and Match Style. — AppKit: `NSUndoManager`
- [macOS] Make Cut remove the selection and replace the pasteboard contents; make Copy duplicate the selection to the pasteboard without changing it. — AppKit: `NSPasteboard`
- [macOS] Make Paste insert the pasteboard contents without changing the pasteboard and remain repeatable. — AppKit: `NSPasteboard`
- [macOS] Make Paste and Match Style adopt the surrounding style. — AppKit text system
- [macOS] Name the non-pasteboard removal command Delete, never Erase or Clear, so it matches the Delete key. — AppKit: `NSMenuItem`
- [macOS] Give Find the standard submenu: Find, Find and Replace, Find Next, Find Previous, Use Selection for Find, Jump to Selection. — AppKit text system
- [macOS] Give Spelling and Grammar the standard submenu: Show Spelling and Grammar, Check Document Now, Check Spelling While Typing, Check Grammar With Spelling, Correct Spelling Automatically. — AppKit text system
- [macOS] Give Substitutions the standard submenu: Show Substitutions, Smart Copy/Paste, Smart Quotes, Smart Dashes, Smart Links, Data Detectors, Text Replacement. — AppKit text system
- [macOS] Give Transformations the standard submenu: Make Uppercase, Make Lowercase, Capitalize. — AppKit text system
- [macOS] Give Speech the standard Start Speaking and Stop Speaking commands. — AppKit text system
- [macOS] Let the system append Start Dictation and Emoji & Symbols at the bottom of Edit. — AppKit: `NSMenu`

### Format, View, app-specific, Window, and Help menus

- [macOS] Include Format only when formatted text editing exists, and order its top-level submenus Font then Text. — AppKit: `NSMenu`
- [macOS] Give Font the standard commands Show Fonts, Bold, Italic, Underline, Bigger, Smaller, Show Colors, Copy Style, Paste Style. — AppKit text system
- [macOS] Give Text the standard commands Align Left, Align Center, Justify, Align Right, Writing Direction, Show Ruler, Copy Ruler, Paste Ruler. — AppKit text system
- [macOS] Use View to customize the appearance of all windows, not to navigate among or manage individual windows. — SwiftUI: `CommandGroup`; AppKit: `NSMenu`
- [macOS] Provide View even if Enter/Exit Full Screen is its only applicable command. — AppKit: `NSMenu`
- [macOS] Make every View show/hide command reflect the current state, such as Show Toolbar only while the toolbar is hidden. — AppKit: `NSMenuItem.title`
- [macOS] Order applicable View commands as Show/Hide Tab Bar, Show All Tabs/Exit Tab Overview, Show/Hide Toolbar, Customize Toolbar, Show/Hide Sidebar, Enter/Exit Full Screen. — AppKit: `NSMenuItem`
- [macOS] Place app-specific menus between View and Window. — SwiftUI: `CommandMenu`
- [macOS] Include all app-specific commands in app-specific menus even when they are infrequent, advanced, or duplicated elsewhere. — SwiftUI: `CommandMenu`
- [macOS] Order app-specific menus to mirror the app’s object hierarchy and from more general or common to more specific or uncommon. — SwiftUI: `CommandMenu`
- [macOS] Provide Window even for a one-window app, including Minimize and Zoom so Full Keyboard Access can invoke them. — AppKit: `NSMenu`
- [macOS] Use Window for navigation and management, never for appearance customization or closing windows. — AppKit: `NSMenu`
- [macOS] Order applicable Window commands as Minimize, Zoom, Show Previous Tab, Show Next Tab, Move Tab to New Window, Merge All Windows, Enter/Exit Full Screen only when View is absent, Bring All to Front, then open-window names. — AppKit: `NSMenuItem`
- [macOS] Make Option change Minimize to Minimize All, Zoom to Zoom All, and Bring All to Front to Arrange in Front. — AppKit: `NSMenuItem.isAlternate`
- [macOS] Keep Zoom distinct from full-screen mode. — AppKit: `NSWindow.zoom(_:)`, `NSWindow.toggleFullScreen(_:)`
- [macOS] List open app-window names alphabetically and omit panels and other modal views. — AppKit: `NSWindow`
- [macOS] Keep Help as the trailing menu and use Help Book so the system supplies menu search. — AppKit: `NSHelpManager`
- [macOS] Keep Help short; place primary help before a separator and registration, release-note, or other secondary links after it. — AppKit: `NSHelpManager`

### Dynamic menu items and menu-bar extras

- [macOS] Make a modifier-revealed dynamic menu item only an advanced shortcut to an action available another way. — AppKit: `NSMenuItem.isAlternate`
- [macOS] Use dynamic items primarily in menu-bar menus, not context or Dock menus. — AppKit: `NSMenuItem.isAlternate`
- [macOS] Require only one modifier key to reveal a dynamic item. — AppKit: `NSMenuItem.isAlternate`
- [macOS] Treat menu-bar space as constrained: keep titles readable even when the system tightens spacing or truncates titles. — AppKit: `NSMenu`
- [macOS] Expect the menu bar to hide in full screen and restore when the pointer reaches the top edge. — AppKit: `NSWindow.toggleFullScreen(_:)`
- [macOS] Use a menu-bar extra only for app-specific functionality that remains useful while the app is not frontmost. — SwiftUI: `MenuBarExtra`; AppKit: `NSStatusBar`
- [macOS] Represent a menu-bar extra with a monochrome icon or SF Symbol that adapts to light, dark, and selected appearances within the 24-point menu-bar height. — SwiftUI: `MenuBarExtra`
- [macOS] Open a menu, not a popover, from a menu-bar extra unless the functionality is too complex for a menu. — SwiftUI: `MenuBarExtra`
- [macOS] Let people opt in to showing a menu-bar extra, usually in Settings or during setup; never force it into the menu bar. — SwiftUI: `MenuBarExtra`
- [macOS] Never rely on a menu-bar extra being present or at a predictable position because the system can hide or rearrange extras. — SwiftUI: `MenuBarExtra`
- [macOS] Expose menu-bar-extra functionality elsewhere, such as the menu bar, app UI, or Dock menu. — SwiftUI: `MenuBarExtra`; AppKit: `applicationDockMenu(_:)`

## [Menus](https://developer.apple.com/design/human-interface-guidelines/menus)

- [all] Label every action item with a succinct verb or verb phrase that states what selecting it does. — SwiftUI: `Menu`; AppKit: `NSMenuItem`
- [all] Use title-style capitalization for menu-item labels. — SwiftUI: `Menu`; AppKit: `NSMenuItem.title`
- [all] Remove unnecessary articles such as “a,” “an,” and “the” from menu-item labels. — AppKit: `NSMenuItem.title`
- [all] Keep unavailable regular-menu items visible and dimmed; if all items are unavailable, keep the menu itself openable. — SwiftUI: `.disabled(_:)`; AppKit: `NSMenuItem.isEnabled`
- [all] Append an ellipsis character only when the action requires more information or another choice before completion. — AppKit: `NSMenuItem.title`
- [all] Use standard icons for standard actions such as Share, Print, and Search. — SwiftUI: `Label`, `Menu`; AppKit: `NSMenuItem.image`
- [all] Add menu-item icons only when they speed recognition or clarify meaning; omit an icon that does not clearly represent the item. — SwiftUI: `Label`, `Menu`
- [all] Give every item in one logical group an icon or give none of them icons. — SwiftUI: `Section`, `Label`, `Menu`
- [all] Put important and frequently used menu items first. — SwiftUI: `Menu`; AppKit: `NSMenu`
- [all] Group logically related items and separate groups visually. — SwiftUI: `Section`, `Divider`; AppKit: `NSMenuItem.separator()`
- [all] Keep a logical command family together even when some members are less frequently used. — SwiftUI: `Section`; AppKit: `NSMenu`
- [all] Keep menus short enough to scan; split an overlong fixed command list into separate menus or a submenu. — SwiftUI: `Menu`; AppKit: `NSMenu`
- [all] Permit scrolling only for inherently dynamic, user-generated lists such as History or Bookmarks. — AppKit: `NSMenu`
- [all] Use submenus sparingly and only for closely related items. — SwiftUI: nested `Menu`; AppKit: `NSMenuItem.submenu`
- [all] Limit submenu nesting to one level and consider a separate menu when a submenu exceeds about five items. — SwiftUI: `Menu`; AppKit: `NSMenu`
- [all] Keep a submenu openable even when all nested commands are unavailable. — AppKit: `NSMenuItem.isEnabled`
- [all] Use a submenu rather than indentation to communicate hierarchy. — SwiftUI: nested `Menu`; AppKit: `NSMenuItem.submenu`
- [all] For a two-state command, use one changeable action label such as Show Map/Hide Map when that remains clear. — AppKit: `NSMenuItem.title`
- [all] Add a verb to a changeable label when bare states such as HDR On/HDR Off could be mistaken for status. — AppKit: `NSMenuItem.title`
- [all] Show both opposing menu items only when simultaneous visibility improves understanding, enabling only the applicable one. — AppKit: `NSMenuItem.isEnabled`
- [all] Use a checkmark to identify attributes currently in effect. — SwiftUI: `Picker` in `Menu`; AppKit: `NSMenuItem.state`
- [all] Offer a single reset item such as Plain when people may need to clear several toggled attributes at once. — SwiftUI: `Button` in `Menu`

## [Context menus](https://developer.apple.com/design/human-interface-guidelines/context-menus)

- [all] Include only relevant, frequently used commands for the current selection or task; exclude advanced and rare commands. — SwiftUI: `.contextMenu`; AppKit: `NSMenu`
- [all] Keep a context menu short. — SwiftUI: `.contextMenu`; AppKit: `NSMenu`
- [all] Provide context menus consistently for equivalent objects and locations throughout the app. — SwiftUI: `.contextMenu`
- [macOS] Duplicate every context-menu command in the main menu bar. — SwiftUI: `.contextMenu`, `CommandMenu`; AppKit: `NSMenu`
- [all] Limit a context-menu submenu to one level and title it so its contents are predictable. — SwiftUI: nested `Menu`
- [all] Hide irrelevant or unavailable context-menu items instead of dimming them. — SwiftUI: conditional menu content; AppKit: `NSMenuDelegate`
- [macOS] Permit unavailable Cut, Copy, and Paste to remain dimmed as the exception to hiding unavailable context commands. — AppKit: `NSMenuItem.isEnabled`
- [all] Put the most frequently used context commands nearest the point where the menu opens, reversing order when needed for menus that open above versus below content. — AppKit: `NSMenu`
- [macOS] Display keyboard shortcuts in main menus, never in context menus. — AppKit: `NSMenuItem.keyEquivalent`
- [all] Use no more than about three separator-defined groups in a context menu. — SwiftUI: `Divider`; AppKit: `NSMenuItem.separator()`
- [all] Omit a context-menu title unless it clarifies which objects the commands affect. — SwiftUI: `Section`
- [all] Use familiar system icons for standard actions such as Copy, Share, and Delete. — SwiftUI: `Label`; AppKit: `NSMenuItem.image`
- [macOS] Reveal a contextual menu with Control-click or secondary click without requiring a custom gesture. — AppKit: `NSMenu.popUpContextMenu(_:with:for:)`

## [Edit menus](https://developer.apple.com/design/human-interface-guidelines/edit-menus)

- [macOS] Make editing commands available both in a contextual edit menu and in the menu-bar Edit menu. — AppKit: `NSMenu`
- [all] Prefer the system-provided edit menu over a custom recreation. — AppKit: `NSMenu`
- [all] Preserve system-standard interactions for revealing an edit menu. — AppKit: `NSMenu`
- [all] Show only context-relevant edit commands, hiding or dimming commands that cannot apply. — AppKit: `NSMenuItem.isEnabled`
- [all] Place custom edit commands near related system commands and keep their number small. — AppKit: `NSMenu`
- [all] Let people select and copy useful noneditable content, but not control labels. — AppKit text system
- [all] Support undo and redo for edit-menu operations whenever possible. — AppKit: `NSUndoManager`
- [all] Avoid redundant onscreen controls for standard edit commands already available through the menu and standard shortcuts. — AppKit: `NSMenu`
- [all] Keep Delete semantically distinct from Cut: Delete removes only; Cut writes to the pasteboard before removal. — AppKit: `NSPasteboard`
- [all] Label custom edit commands with short verbs or verb phrases. — AppKit: `NSMenuItem.title`

## [Dock menus](https://developer.apple.com/design/human-interface-guidelines/dock-menus)

- [macOS] Make every custom Dock-menu command available elsewhere in the menu bar or app UI. — AppKit: `applicationDockMenu(_:)`
- [macOS] Limit custom Dock items to high-value actions useful when the app is not frontmost or has no windows. — AppKit: `applicationDockMenu(_:)`
- [macOS] Consider listing current or recent windows in the Dock menu for direct navigation. — AppKit: `applicationDockMenu(_:)`
- [macOS] Label Dock-menu items succinctly and organize them with the same rules as other menus. — AppKit: `NSMenu`, `NSMenuItem`

## [Buttons](https://developer.apple.com/design/human-interface-guidelines/buttons)

- [all] Give each button a clear style, understandable content, and correct semantic role. — SwiftUI: `Button`, `ButtonRole`; AppKit: `NSButton`
- [all] Keep enough clear space around a button for visual separation and an effective hit region of at least 44 by 44 points. — SwiftUI: `Button`, `.contentShape(_:)`
- [all] Give every custom button a visible pressed state. — SwiftUI: `ButtonStyle`
- [all] Use system button styles to inherit interaction states, accessibility behavior, and appearance adaptation. — SwiftUI: `ButtonStyle`; AppKit: `NSButton`
- [all] Use a prominent visual style for the one or two most likely actions in a view; do not make many actions prominent. — SwiftUI: `.buttonStyle(.borderedProminent)` or `.buttonStyle(.glassProminent)`
- [all] Distinguish the preferred choice by style, never by making adjacent buttons different sizes. — SwiftUI: `ButtonStyle`
- [all] Keep button labels monochrome over already bright or colorful content instead of applying a competing accent color. — SwiftUI: `.tint(_:)`
- [macOS] Adopt the Liquid Glass button styles by semantic prominence rather than drawing custom glass: use `.buttonStyle(.glass)` for standard glass actions and `.buttonStyle(.glassProminent)` for the primary glass action. — SwiftUI: `.buttonStyle(.glass)`, `.buttonStyle(.glassProminent)`
- [all] Make each button’s purpose evident from a symbol, a short text label, or both. — SwiftUI: `Button`, `Label`; AppKit: `NSButton`
- [macOS] Supply a concise tooltip for an icon-only or otherwise ambiguous button. — SwiftUI: `.help(_:)`; AppKit: `NSView.toolTip`
- [all] Use familiar SF Symbols for familiar actions, including `square.and.arrow.up` for Share. — SwiftUI: `Label`, `Image(systemName:)`
- [all] Prefer a short, title-capitalized text label beginning with a verb when text communicates the action more clearly than an icon. — SwiftUI: `Button`
- [all] Assign the primary role only to the action people are most likely to choose and make it respond to Return where appropriate. — SwiftUI: `.keyboardShortcut(.defaultAction)`; AppKit: `NSButton.keyEquivalent`
- [all] Never assign the primary role to a destructive action, even when destruction is the most likely choice. — SwiftUI: `Button(role: .destructive)`
- [all] Use the destructive role so the system supplies destructive semantics and red appearance. — SwiftUI: `Button(role: .destructive)`
- [macOS] Use a push button as the standard macOS action button. — AppKit: `NSButton`
- [macOS] Use a flexible-height push button only for two-line text, a tall icon, or other tall/variable content; otherwise use a standard push button. — AppKit: `NSButton.BezelStyle.flexiblePush`
- [macOS] Append an ellipsis to a push-button title when it opens another window, view, or app for more input. — AppKit: `NSButton.title`
- [macOS] Consider spring loading when dragging over a button with a pressure-sensitive trackpad. — AppKit: `NSButton`
- [macOS] Use square/gradient buttons for view-related row actions, keep them in the window body, and never put them in a toolbar or status bar. — AppKit: `NSButton.BezelStyle.smallSquare`
- [macOS] Put a symbol or icon, not text, in a square button and prefer an SF Symbol. — AppKit: `NSButton.BezelStyle.smallSquare`
- [macOS] Do not add an introductory label for square buttons when their nearby view supplies context. — AppKit: `NSButton.BezelStyle.smallSquare`
- [macOS] Use the system question-mark help button, open the most context-specific help topic possible, and include no more than one help button per window. — AppKit: `NSButton`
- [macOS] Place a help button in the window body opposite and aligned with dismissal buttons, or in a lower corner when no dismissal buttons exist; never put it in a toolbar or status bar. — AppKit: `NSButton`
- [macOS] Do not add explanatory text next to a system help button. — AppKit: `NSButton`
- [macOS] Keep image buttons in the window body, not toolbars or status bars; use a toolbar item there instead. — AppKit: `NSButton`, `NSToolbarItem`
- [macOS] Put about 10 pixels of padding between an image and its image-button edges, and avoid a system border unless needed. — AppKit: `NSButton.isBordered`
- [macOS] Place any image-button label below the image button. — AppKit: `NSButton`

## [Pop-up buttons](https://developer.apple.com/design/human-interface-guidelines/pop-up-buttons)

- [all] Use a pop-up button only for a flat list of mutually exclusive options or states. — SwiftUI: `Picker` with `MenuPickerStyle`; AppKit: `NSPopUpButton`
- [all] Make a pop-up button’s displayed content update to the current selection. — SwiftUI: `Picker`; AppKit: `NSPopUpButton`
- [all] Use a pull-down button instead when items perform actions, permit multiple selection, or require a submenu. — AppKit: `NSPopUpButton.pullsDown`
- [all] Provide a useful default selection, preferably the option most people are likely to choose. — SwiftUI: `Picker`; AppKit: `NSPopUpButton.selectItem(_:)`
- [all] Make the option set predictable without opening the pop-up by supplying an introductory label or a label that states the control’s effect. — SwiftUI: `Picker`
- [all] Prefer a pop-up button when space is limited and every option need not remain visible. — SwiftUI: `MenuPickerStyle`; AppKit: `NSPopUpButton`
- [all] Add a Custom option only when it prevents rarely needed controls or choices from cluttering the main interface. — AppKit: `NSPopUpButton`

## [Pull-down buttons](https://developer.apple.com/design/human-interface-guidelines/pull-down-buttons)

- [all] Use a pull-down button for commands or items directly related to the button’s action. — SwiftUI: `Menu`; AppKit: `NSPopUpButton.pullsDown`
- [all] Keep a pull-down button’s label stable; never change it to reflect the last command selected. — SwiftUI: `Menu`; AppKit: `NSPopUpButton.pullsDown`
- [all] Use a pop-up button instead when presenting mutually exclusive noncommand choices. — SwiftUI: `Picker`; AppKit: `NSPopUpButton`
- [all] Never hide all of a view’s primary actions in one pull-down button. — SwiftUI: `Menu`
- [all] Aim for at least three pull-down items so opening the menu is worthwhile; use direct buttons or toggles for only one or two items. — SwiftUI: `Menu`, `Button`, `Toggle`
- [all] Keep the pull-down list short enough to scan quickly. — SwiftUI: `Menu`
- [all] Add a menu title only when a succinct title contributes information not already conveyed by the button and items. — SwiftUI: `Section`
- [all] Mark destructive items visibly and require confirmation before data loss. — SwiftUI: `Button(role: .destructive)`, `confirmationDialog`
- [all] Add an icon to a pull-down item only when it clarifies meaning. — SwiftUI: `Label`, `Image(systemName:)`

## [Segmented controls](https://developer.apple.com/design/human-interface-guidelines/segmented-controls)

- [all] Use a segmented control only for closely related choices or actions affecting one object, state, or view. — SwiftUI: `Picker` with `.pickerStyle(.segmented)`; AppKit: `NSSegmentedControl`
- [macOS] Permit either one selected segment or multiple selected segments only when the semantics call for single- or multi-choice selection. — AppKit: `NSSegmentedControl`
- [all] Use momentary tracking when segments are a set of actions and show no selection state. — AppKit: `NSSegmentedControl.SwitchTracking.momentary`
- [all] Keep one segmented control semantically uniform: never mix action segments with selection segments. — AppKit: `NSSegmentedControl`
- [all] Use a segmented control when persistent grouping or immediately visible selection state is important. — SwiftUI: `.pickerStyle(.segmented)`
- [all] Limit a wide segmented control to about five to seven segments. — SwiftUI: `.pickerStyle(.segmented)`
- [all] Keep segment widths equal and keep icon/title widths visually consistent where possible. — AppKit: `NSSegmentedControl`
- [all] Use either text or images across a single control, never a mixture. — SwiftUI: `Picker`; AppKit: `NSSegmentedControl`
- [all] Keep the content in every segment similar in visual size. — AppKit: `NSSegmentedControl`
- [all] Label segments with title-capitalized nouns or noun phrases. — SwiftUI: `Picker`
- [macOS] Add introductory text when needed to clarify a segmented control, and add a label or tooltip for each icon segment. — SwiftUI: `.help(_:)`; AppKit: `NSView.toolTip`
- [macOS] Use a tab view, not a segmented control, to switch the main window area; reserve segmented view switching for a toolbar or inspector. — SwiftUI: `TabView`, `Picker`; AppKit: `NSTabView`, `NSSegmentedControl`
- [macOS] Consider spring loading when dragging over a segment with a pressure-sensitive trackpad. — AppKit: `NSSegmentedControl`

## [Toggles](https://developer.apple.com/design/human-interface-guidelines/toggles)

- [all] Use a toggle only for two opposing values that change the state of content or a view. — SwiftUI: `Toggle`; AppKit: `NSButton.ButtonType.toggle`, `NSSwitch`
- [all] Identify the exact setting, view, or content a toggle controls through context, a label, or an unambiguous icon. — SwiftUI: `Toggle`
- [all] Make on, off, and mixed states visibly distinct without relying on color alone. — SwiftUI: `ToggleStyle`; AppKit: `NSButton.state`
- [all] When a button behaves like a toggle, change its appearance—typically its background—to reflect selection. — SwiftUI: `ToggleStyle`
- [macOS] Keep switches, checkboxes, and radio buttons in the window body, never in a toolbar or status bar. — SwiftUI: `Toggle`; AppKit: `NSSwitch`, `NSButton`
- [macOS] Prefer a switch for an emphasized setting or one that controls a larger group of functionality. — SwiftUI: `.toggleStyle(.switch)`
- [macOS] Use a mini switch for one row in a grouped form; use a regular switch for a parent setting and mini switches for children when showing hierarchy. — SwiftUI: `GroupedFormStyle`, `ControlSize.mini`
- [macOS] Do not replace an existing checkbox with a switch without a substantive semantic reason. — SwiftUI: `ToggleStyle`
- [macOS] Use checkboxes rather than switches to present a hierarchy of settings and communicate parent-child dependencies through alignment and indentation. — AppKit: `NSButton.ButtonType.switch`
- [macOS] Show a checkbox’s mixed state when subordinate checkboxes do not share one state. — AppKit: `NSButton.allowsMixedState`
- [macOS] Use radio buttons for more than two mutually exclusive labeled options; use checkboxes when multiple selections are allowed. — AppKit: `NSButton.ButtonType.radio`
- [macOS] Keep radio-button groups to roughly two through five options; use a pop-up button for more than about five. — AppKit: `NSButton.ButtonType.radio`, `NSPopUpButton`
- [macOS] Use one checkbox, not one radio button, for a single on/off setting unless paired radio labels are necessary to explain the opposing states. — AppKit: `NSButton`
- [macOS] Space horizontal radio buttons using the width required by the longest label. — AppKit: `NSButton`

## [Sliders](https://developer.apple.com/design/human-interface-guidelines/sliders)

- [all] Customize a slider’s track, thumb, tint, or endpoint icons only when customization communicates purpose or fits the app without reducing clarity. — SwiftUI: `Slider`; AppKit: `NSSlider`
- [all] Put a horizontal slider’s minimum at the leading side and maximum at the trailing side; put a vertical slider’s minimum at the bottom and maximum at the top. — SwiftUI: `Slider`; AppKit: `NSSlider`
- [all] Pair a slider with a text field when people need an exact value and with a stepper when they need precise whole-step changes. — SwiftUI: `Slider`, `TextField`, `Stepper`
- [macOS] Provide live feedback as the slider value changes when the result can update safely in real time. — SwiftUI: `Slider`; AppKit: `NSSlider`
- [macOS] Use a horizontal slider for a fixed start-to-end range and a circular slider for repeating or unbounded rotational values. — AppKit: `NSSlider`
- [macOS] Introduce a slider with a sentence-capitalized label ending in a colon when context does not already identify it. — AppKit: `NSSlider`
- [macOS] Add tick marks when they improve understanding or precision. — AppKit: `NSSlider.numberOfTickMarks`
- [macOS] Label only the tick marks needed for clarity—often just minimum and maximum—and provide a tooltip that reveals the thumb value. — AppKit: `NSSlider`, `NSView.toolTip`

## [Steppers](https://developer.apple.com/design/human-interface-guidelines/steppers)

- [all] Place a stepper next to a field or label that makes its current value and target obvious because the stepper itself shows no value. — SwiftUI: `Stepper`; AppKit: `NSStepper`
- [all] Pair a stepper with a text field when large value changes or direct entry are likely; use the stepper alone only for a few small increments. — SwiftUI: `Stepper`, `TextField`; AppKit: `NSStepper`
- [macOS] Consider making Shift-click change a large-range stepper by a larger increment such as ten times its normal step. — AppKit: `NSStepper`

## [Text fields](https://developer.apple.com/design/human-interface-guidelines/text-fields)

- [all] Use a text field only for a small amount of information; use a text view for longer text. — SwiftUI: `TextField`, `TextEditor`; AppKit: `NSTextField`
- [all] Show placeholder text that communicates the expected input and add a persistent external label when the purpose must remain visible after typing begins. — SwiftUI: `TextField`
- [all] Use a secure field for passwords and other private data. — SwiftUI: `SecureField`
- [all] Size a text field to suggest the expected quantity of text. — SwiftUI: `TextField`; AppKit: `NSTextField`
- [all] Space multiple fields evenly, stack them vertically where possible, and use consistent widths for fields that accept similar quantities. — SwiftUI: `Form`, `VStack`
- [all] Make Tab move focus through fields in a logical sequence. — SwiftUI: `FocusState`; AppKit: `NSWindow.initialFirstResponder`, `nextKeyView`
- [all] Validate at the contextually correct time: after focus leaves for formats such as email, but before focus leaves when immediate validity is required for a username or password. — SwiftUI: `TextField`
- [all] Use a locale-aware number formatter for numeric, decimal, percentage, and currency fields; never assume one locale’s representation. — SwiftUI: `TextField(value:format:)`; AppKit: `NumberFormatter`
- [all] Choose clipping, character wrapping, word wrapping, or start/middle/end truncation to match the field’s content. — AppKit: `NSTextField`
- [macOS] Add an expansion tooltip when clipped or truncated text needs to remain inspectable. — AppKit: `NSTextField`
- [macOS] Use a combo box when a field needs both free text input and a predefined choice list. — AppKit: `NSComboBox`

## [Combo boxes](https://developer.apple.com/design/human-interface-guidelines/combo-boxes)

- [macOS] Use a combo box only when people may either type a custom value or select one predefined value. — AppKit: `NSComboBox`
- [macOS] Do not add a typed custom value to the predefined list automatically. — AppKit: `NSComboBox`
- [macOS] Populate the combo field with a meaningful default from the predefined list, not necessarily the first item. — AppKit: `NSComboBox`
- [macOS] Introduce a combo box with a title-capitalized label ending in a colon that describes the type of choices. — AppKit: `NSComboBox`
- [macOS] Offer only relevant, likely predefined choices while preserving custom entry. — AppKit: `NSComboBox`
- [macOS] Keep every list item no wider than the combo-box text field so the selected value does not truncate. — AppKit: `NSComboBox`

## [Pickers](https://developer.apple.com/design/human-interface-guidelines/pickers)

- [all] Use a picker for a medium-to-long list; use a pull-down button for a short list and a list or table for a very large set. — SwiftUI: `Picker`; AppKit: `NSDatePicker`
- [all] Order picker values predictably and logically so hidden values can be anticipated. — SwiftUI: `Picker`
- [all] Keep a picker near the field it edits rather than navigating to a different view. — SwiftUI: `Picker`, `popover`
- [all] Increase date-picker minute intervals only by a value that divides evenly into 60. — SwiftUI: `DatePicker`; AppKit: `NSDatePicker`
- [macOS] Use the textual date-picker style for constrained space and precise date/time entry. — AppKit: `NSDatePicker`
- [macOS] Use the graphical date-picker style for calendar browsing, range selection, or a clock-face presentation. — AppKit: `NSDatePicker`

## [Color wells](https://developer.apple.com/design/human-interface-guidelines/color-wells)

- [all] Prefer the system color picker to provide familiar behavior and cross-app saved colors. — AppKit: `NSColorWell`
- [macOS] Highlight the active color well, open a color picker on click, and update the well immediately after selection. — AppKit: `NSColorWell`
- [macOS] Support dragging colors between color wells and from the color picker into a well. — AppKit: `NSColorWell`

## [Path controls](https://developer.apple.com/design/human-interface-guidelines/path-controls)

- [macOS] Put a path control in the window body, never in a toolbar or status bar. — AppKit: `NSPathControl`
- [macOS] Show the selected item’s path, or the current folder’s path when nothing is selected. — AppKit: `NSPathControl`

## [Token fields](https://developer.apple.com/design/human-interface-guidelines/token-fields)

- [macOS] Use tokens to represent individually selectable and reorderable text objects such as recipients or search terms. — AppKit: `NSTokenField`
- [macOS] Offer relevant suggestions while text is entered and convert the selected suggestion into one token. — AppKit: `NSTokenField`
- [macOS] Add a context menu when it provides useful token-specific information or editing commands. — AppKit: `NSTokenField`, `NSMenu`
- [macOS] Support comma as the default text-to-token delimiter and add Return or another shortcut only when it improves entry. — AppKit: `NSTokenField`
- [macOS] Delay suggestions when immediate suggestions distract people while typing. — AppKit: `NSTokenField`

## [Search fields](https://developer.apple.com/design/human-interface-guidelines/search-fields)

- [all] Include the standard Search icon, Clear button, and placeholder in a search field. — SwiftUI: `.searchable(text:placement:prompt:)`; AppKit: `NSSearchField`
- [all] Use placeholder text to state the searchable scope or teach what content search covers. — SwiftUI: `.searchable(text:prompt:)`
- [all] Start searching as soon as the person types when response cost and result quality permit. — SwiftUI: `.searchable`
- [all] Offer recent or predictive search suggestions when they help people search faster. — SwiftUI: `.searchSuggestions(_:)`
- [all] Rank the most relevant results first and categorize results when categories improve scanning. — SwiftUI: `List`
- [all] Provide filtering when people need to narrow results. — SwiftUI: `.searchScopes(_:)`
- [all] Use a scope bar only for clearly defined search categories. — SwiftUI: `.searchScopes(_:)`
- [all] Default search to the broadest useful scope and let people narrow it. — SwiftUI: `.searchScopes(_:)`
- [all] Use editable tokens for common terms or attributes that act as filters, and pair them with suggestions so available tokens are discoverable. — SwiftUI: search tokens APIs; AppKit: `NSSearchField`, `NSTokenField`
- [macOS] Put search at the trailing side of the toolbar for common cross-column or detail-view searches. — SwiftUI: `.searchable(placement:)`; AppKit: `NSSearchField`, `NSToolbarItem`
- [macOS] Put search at the top of the sidebar when it filters sidebar content or navigation. — SwiftUI: `.searchable(placement:)`
- [macOS] Make search a sidebar or tab-bar item when discovery, rich suggestions, categories, or recent searches need a dedicated area. — SwiftUI: `TabView`, `NavigationSplitView`, `.searchable`
- [macOS] Consider focusing the field immediately when people enter a dedicated search area. — SwiftUI: `FocusState`
- [macOS] Keep search usable and contextually placed as the window resizes. — SwiftUI: `.searchable(placement:)`; AppKit: `NSSearchField`

## [Progress indicators](https://developer.apple.com/design/human-interface-guidelines/progress-indicators)

- [all] Show progress only while an operation is ongoing and remove the indicator after completion. — SwiftUI: `ProgressView`; AppKit: `NSProgressIndicator`
- [all] Use a determinate indicator only for a task with a measurable, well-defined duration or total. — SwiftUI: `ProgressView(value:total:)`; AppKit: `NSProgressIndicator.isIndeterminate = false`
- [all] Use an indeterminate indicator only for genuinely unquantifiable work such as loading or synchronizing complex data. — SwiftUI: `ProgressView()`; AppKit: `NSProgressIndicator.isIndeterminate = true`
- [all] Prefer determinate progress whenever honest measurement is possible because it helps people estimate the remaining wait. — SwiftUI: `ProgressView(value:total:)`
- [all] Report determinate progress accurately and pace advancement so a fast first 90 percent followed by a long final 10 percent never misleads people. — SwiftUI: `ProgressView(value:total:)`
- [all] Keep every active progress indicator moving; if work stalls, replace unexplained motionlessness with an explanation and recovery action. — SwiftUI: `ProgressView`
- [all] Switch an indeterminate bar to a determinate bar as soon as the total becomes knowable. — SwiftUI: `ProgressView`; AppKit: `NSProgressIndicator.isIndeterminate`
- [all] Never morph a circular spinner into a linear bar when switching progress modes; keep the indicator’s shape stable. — SwiftUI: `ProgressViewStyle`
- [all] Add a succinct, specific task description only when it contributes context; never use empty labels such as “Loading” or “Authenticating.” — SwiftUI: `ProgressView` label
- [all] Put progress in a consistent location within and across views. — SwiftUI: `ProgressView`
- [all] Provide Cancel when interruption is safe; add Pause when cancellation would discard useful partial work. — SwiftUI: `Button`, `ProgressView`
- [all] Warn with an alert when cancellation loses progress and offer both confirm-cancel and resume choices. — SwiftUI: `alert`, `Button`
- [macOS] Use a spinner for a background operation or constrained space such as inside a field or next to a control. — SwiftUI: `ProgressView()`; AppKit: `NSProgressIndicator`
- [macOS] Do not label a spinner when the initiating action already makes its purpose obvious. — SwiftUI: `ProgressView().labelsHidden()`

## [Gauges](https://developer.apple.com/design/human-interface-guidelines/gauges)

- [all] Label the current value and both range endpoints succinctly wherever the gauge style displays them so VoiceOver can describe the range. — SwiftUI: `Gauge`
- [all] Use a gradient along a gauge path only when the color progression communicates the range’s meaning. — SwiftUI: `Gauge`, `.tint(_:)`
- [macOS] Use a level indicator for a numerical capacity, rating, or—rarely—relevance value. — AppKit: `NSLevelIndicator`
- [macOS] Use a continuous capacity indicator for a large range whose discrete segments would be too small to interpret. — AppKit: `NSLevelIndicator`
- [macOS] Change a capacity indicator’s fill color only to mark meaningful thresholds, and use tiered colors when several threshold bands must remain visible. — AppKit: `NSLevelIndicator`
- [macOS] Use the relevance style only for comparative relevance, such as ranked search results. — AppKit: `NSLevelIndicator`

## [Keyboards](https://developer.apple.com/design/human-interface-guidelines/keyboards)

### General shortcut rules

- [all] Support Full Keyboard Access so people can navigate and activate windows, menus, controls, and system features without a pointer. — AppKit: `NSApplication.isFullKeyboardAccessEnabled`
- [all] Keep every applicable standard shortcut’s standard meaning; repurpose one only when its standard action is genuinely absent from the app. — SwiftUI: `KeyboardShortcut`; AppKit: `NSMenuItem.keyEquivalent`
- [all] Define custom shortcuts only for the most frequently used app-specific commands. — SwiftUI: `KeyboardShortcut`
- [all] Use Command as the primary custom-shortcut modifier. — SwiftUI: `KeyboardShortcut`
- [all] Use Shift as a secondary modifier for a related variant of a command. — SwiftUI: `KeyboardShortcut`
- [all] Use Option sparingly for less-common or power-user commands. — SwiftUI: `KeyboardShortcut`
- [all] Avoid Control in custom shortcuts because the system reserves it broadly for focus, capture, and systemwide features. — SwiftUI: `KeyboardShortcut`
- [all] List multiple modifiers in this exact order: Control, Option, Shift, Command. — SwiftUI: `EventModifiers`
- [all] Do not list Shift separately when the primary key is already the upper character of a two-character key; write Command–Question Mark, not Shift–Command–Slash. — SwiftUI: `KeyboardShortcut`
- [all] Let the system localize primary keys and modifiers and mirror shortcuts in right-to-left layouts. — SwiftUI: `KeyboardShortcut`
- [all] Do not create an unrelated shortcut by adding a modifier to a standard shortcut; for example, keep Shift–Command–Z related to Undo/Redo. — SwiftUI: `KeyboardShortcut`
- [all] Avoid nonalphabetic primary keys that require Option on some keyboard layouts; if an extra modifier is unavoidable, prefer an alphabetic primary key. — SwiftUI: `KeyboardShortcut`

### System-reserved shortcuts

- [macOS] Reserve Command–Space for Spotlight, Option–Command–Space for Spotlight results, and Control–Command–Space for Special Characters. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Command–Tab and Shift–Command–Tab for forward and reverse app switching. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Control–Tab and Control–Shift–Tab for moving between control groups or tables. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Make Escape cancel the current action and reserve Option–Command–Escape for Force Quit. — SwiftUI: `.keyboardShortcut(.cancelAction)`
- [macOS] Reserve Control–Command–Eject for save/quit/restart and Control–Option–Command–Eject for save/quit/shut down. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Control–F1 for Full Keyboard Access; Control–F2 for the menu bar; Control–F3 for the Dock; Control–F4/Control–Shift–F4 for next/previous window; Control–F5 for the toolbar; Control–F6/Control–Shift–F6 for next/previous panel; Control–F7 for temporary keyboard-access override. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Command–F5 for VoiceOver and F11 for Show Desktop. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Command–Grave Accent and Shift–Command–Grave Accent for next and previous windows in the frontmost app, and Option–Command–Grave Accent for window-drawer focus. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Option–Command–Minus and Option–Command–Equal for screen zoom out/in, Option–Command–8 for screen zoom toggle, and Control–Option–Command–8 for color inversion. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Shift–Command–3/4 for screenshot-to-file and Control–Shift–Command–3/4 for screenshot-to-clipboard. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Option–Command–D for Dock visibility, Control–Command–D for Dictionary lookup, Shift–Command–Q for logout, and Option–Shift–Command–Q for logout without confirmation. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Reserve Control–Space for the previous input source, Control–Option–Space for the next input source, and Command–Left/Right Arrow for system/Roman keyboard layouts. — AppKit: `NSMenuItem.keyEquivalent`

### Standard app-command shortcuts

- [macOS] Bind Command–Comma to Settings and Command–Question Mark to Help. — SwiftUI: `Settings`, `.keyboardShortcut`; AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–Period to Cancel. — SwiftUI: `.keyboardShortcut(.cancelAction)`
- [macOS] Bind Command–A to Select All and Shift–Command–A to Deselect All when deselection exists. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–B/I/U to Bold, Italic, and Underline. — AppKit text system
- [macOS] Bind Command–C/X/V to Copy, Cut, and Paste. — AppKit: `NSPasteboard`
- [macOS] Bind Option–Shift–Command–V to Paste and Match Style; reserve Shift–Command–V for Paste As, Option–Command–V for Apply Style, and Control–Command–V for Apply Formatting. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–E to Use Selection for Find, Command–F to Find, Command–G to Find Next, and Shift–Command–G to Find Previous. — AppKit text system
- [macOS] Bind Option–Command–F to focus the search field and Control–Command–F to Enter Full Screen. — SwiftUI: `.searchable`, `.keyboardShortcut`; AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–H to Hide This App and Option–Command–H to Hide Others. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–J to Jump/Scroll to Selection. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–M to Minimize and Option–Command–M to Minimize All. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–N to New, Command–O to Open, Command–S to Save, Shift–Command–S to Duplicate or Save As, Command–P to Print, and Shift–Command–P to Page Setup. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–Q to Quit. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–T to Show Fonts and Option–Command–T to Show/Hide Toolbar. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–W to Close Window, Shift–Command–W to Close File and associated windows, and Option–Command–W to Close All Windows. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–Z to Undo and Shift–Command–Z to Redo when Undo and Redo are separate commands. — AppKit: `NSUndoManager`
- [macOS] Bind Command–Minus/Shift–Command–Equal to decrease/increase selection size when those operations exist. — AppKit: `NSMenuItem.keyEquivalent`
- [macOS] Bind Command–Left Bracket, Command–Pipe, and Command–Right Bracket to left, center, and right alignment. — AppKit text system
- [macOS] Bind Command–Colon to Show Spelling and Command–Semicolon to Find Misspelled Words. — AppKit text system
- [macOS] Bind Shift–Command–C to Show Colors, Option–Command–C to Copy Style, and Control–Command–C to Copy Formatting. — AppKit text system
- [macOS] Preserve standard Shift/Option/Command plus Arrow selection extension by character, word, line, paragraph, or document boundary, and Control plus Arrow focus movement between values or cells. — AppKit text system

## Contradictions with pre-2025 practice

- [all] Permit menu-item icons when they improve scanning or clarify meaning; the current HIG no longer supports the old blanket practice of text-only menu items. Use icons sparingly, use standard icons for standard actions, and apply them to every item in a group or none. — SwiftUI: `Label`, `Menu`; AppKit: `NSMenuItem.image` (guidance added July 28, 2025 and revised June 8, 2026)
- [macOS] Treat Liquid Glass as a system-owned button appearance, not a material to imitate with custom blurs, borders, or highlights. — SwiftUI: `.buttonStyle(.glass)`, `.buttonStyle(.glassProminent)` (button guidance updated December 16, 2025)
- [all] Establish hierarchy with semantic button style rather than unequal button size; make only one or two actions prominent and keep adjacent options the same size. — SwiftUI: `.buttonStyle(.glassProminent)`, `.buttonStyle(.borderedProminent)` (button-style guidance updated June 9, 2025)
- [all] Keep button labels monochromatic when colorful content already dominates the content layer; do not automatically tint every actionable label with the app accent color. — SwiftUI: `.tint(_:)` (Liquid Glass color guidance reflected in the December 2025 update)
- [macOS] Treat the menu bar as the complete, primary command-discovery surface even when commands also exist in toolbars, inspectors, context menus, or other UI; do not hide advanced or infrequent commands merely to simplify the menu bar. — SwiftUI: `CommandMenu`, `CommandGroup`
- [macOS] Keep unavailable menu-bar commands visible and disabled, but hide unavailable context-menu commands except Cut, Copy, and Paste; do not apply one visibility policy to both menu types. — SwiftUI: `.disabled(_:)`, conditional `.contextMenu` content; AppKit: `NSMenuItem.isEnabled`
- [macOS] Place toolbar search at the trailing side for common search, use the top of a sidebar when filtering that sidebar, and use a dedicated sidebar/tab area for discovery-rich search; do not assume every Mac search field belongs only in the trailing toolbar. — SwiftUI: `.searchable(placement:)`, `NavigationSplitView`, `TabView` (macOS/iPadOS guidance consolidated June 9, 2025)
- [all] Use determinate progress only when the total is honestly measurable and change an indeterminate bar to determinate only after it becomes knowable; never show invented percentages or a deceptive fast-first/slow-last progression. — SwiftUI: `ProgressView(value:total:)`
