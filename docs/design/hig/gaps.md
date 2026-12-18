# HIG gap-closure rules

## [Machine learning](https://developer.apple.com/design/human-interface-guidelines/machine-learning)

- [all] Classify each model-powered feature as critical or complementary, private or public, proactive or reactive, visible or invisible, and dynamic or static before choosing its accuracy, feedback, privacy, and update experience.
- [all] Set a higher reliability bar when model output is central to the feature, is proactive, or concerns sensitive data.
- [all] Protect personal information used by machine-learning features at all times.
- [all] Request explicit feedback only when it is necessary, make it voluntary, and prefer implicit feedback when it can provide the needed signal.
- [all] Describe the consequence of feedback with direct language rather than vague labels such as “dislike.”
- [all] Pair a feedback icon with a textual description and never make the icon the only explanation.
- [all] Offer progressively more specific feedback choices when they help people clarify the requested change.
- [all] Apply feedback immediately and preserve its effect throughout the app.
- [all] Interpret feedback in its time and context; do not assume a person always wants otherwise-liked content.
- [all] Secure implicit-feedback data and explain collection so people can control or restrict its flow.
- [all] Do not silently assume that implicit feedback may be shared across apps.
- [all] Preserve opportunities to explore new interests instead of letting implicit feedback only reinforce past behavior.
- [all] Infer intent from multiple signals instead of relying on one indirect behavior.
- [all] Withhold suggestions derived from sensitive topics when another person could see a shared device or account.
- [all] Prioritize recent feedback when preferences may change, and fall back to historical feedback only as needed.
- [all] Match an adaptive feature’s update cadence to the person’s mental model rather than continuously changing results without reason.
- [all] Re-evaluate the interpretation of implicit feedback after UI changes that alter available or visible actions.
- [all] Use calibration only when a feature cannot work without it; otherwise prefer feedback mechanisms.
- [all] Explain why calibration information is needed by describing the feature benefit, not its implementation.
- [all] Collect only the information essential to calibration, ask for it no more than necessary, and avoid difficult lookup or performance tasks.
- [all] State a calibration goal, show progress, provide actionable help if progress stalls without assigning blame, and confirm success with a clear route to the feature.
- [all] Let people cancel calibration at any time without judgment and let them later edit or remove calibrated information.
- [all] Match correction affordances to the severity of a model mistake and make frequent or predictable mistakes easy to correct.
- [all] Avoid proactive model mistakes because unsolicited results tolerate less error and can feel like lost control.
- [all] Monitor aggregate accuracy so improving one prediction category does not silently worsen another.
- [all] Show the steps an automated feature took and use familiar controls for the corresponding correction or refinement.
- [all] Apply a correction immediately, retain it, and let people undo or correct their correction.
- [all] Do not make correction effort exceed the value of the automation, and never use corrections to compensate for low-quality output.
- [all] Learn from corrections only when doing so will improve future quality.
- [all] Prefer guided correction choices when they reduce effort; combine them with freeform input when custom correction is necessary.
- [all] Offer diverse alternatives when presenting multiple results, place the most likely option first when ranking is valid, and avoid presenting so many that comparison is burdensome.
- [all] Make alternatives easy to distinguish with concise difference-focused descriptions or categories.
- [all] Learn from option selection only when that learning improves future options and does not perpetuate wrong results.
- [all] Verify that a model-confidence value correlates with result quality across thresholds and app versions before using it in the interface.
- [all] Translate confidence into a familiar concept; prefer result order over raw confidence display.
- [all] Use semantic likelihood categories for direct confidence display unless the result is inherently statistical, in which case use numerical values, ranges, or percentages.
- [all] Present high-confidence results directly, ask for confirmation at lower confidence, and hide low-confidence proactive results when they would undermine trust.
- [all] Use factual, objective attributions to explain a result’s basis without exposing model mechanics or implying emotional understanding.
- [all] Make attributions specific enough to distinguish choices but not so specific that they feel surveillant, and avoid technical or statistical jargon unless the result is itself statistical.
- [all] Set realistic expectations for meaningful limitations, show how to obtain better results, and explain why an unsatisfactory result occurred when that helps people adapt.
- [all] Notify people when a meaningful limitation is resolved so they can revise an outdated mental model.
- [all] Use `CreateML` to create models and `CoreML` to integrate models when those frameworks fit the feature.

## [Generative AI](https://developer.apple.com/design/human-interface-guidelines/generative-ai)

- [all] Design generative-AI experiences to be inclusive, careful, privacy-protecting, and robust to unpredictable outputs.
- [all] Keep people in control of AI-assisted decisions, let them dismiss unwanted output, and provide undo, retry, or revert for disputed transformations.
- [all] Identify clearly where and when AI is used; never present AI-generated content as human-authored.
- [all] Set expectations about AI capability and limitations before use, and offer tutorials or curated suggestions for open-ended features.
- [all] Do not infer personal attributes; ask for necessary information and seek clarity rather than assuming identity, relationships, or cultural traits.
- [all] Test generative-AI experiences with diverse groups to find stereotypes and accessibility or inclusion failures.
- [all] Offer generative features only when they provide clear value such as time saved, improved communication, or enhanced creativity.
- [all] Prefer on-device processing when it meets the need, minimize server-shared data when server processing is necessary, and weigh privacy against capability and performance.
- [all] Get explicit permission before using personal information or usage data, request only what is necessary, and provide a clear opt-out.
- [all] Explain concisely and specifically how personal information benefits the feature, how the app and model use or store it, and whether it is used for training or improvement.
- [all] Treat sensitive information, messages, and photos with extra care and account for third-party privacy practices and output leakage.
- [all] Guide people toward quality results with diverse predefined example inputs.
- [all] State clearly that generated content can contain errors, scope requests carefully, and avoid unverified factual generation or high-harm decisions.
- [all] Do not automate destructive actions such as deletion or purchase; require permission before actions that are difficult to reverse or have harmful consequences.
- [all] Put Edit, Undo, Retry, or Adjust affordances near generated content and signal clearly when an adjustment takes effect.
- [all] When a request is blocked or produces an undesirable result, explain the issue plainly, coach toward improvement, and offer example requests that can work.
- [all] Test out-of-scope, vague, ambiguous, sensitive, controversial, harmful, and incorrect-result requests; use the results to improve mitigation and responses.
- [all] Strive to avoid reproducing copyrighted content by curating inputs, using protected models or approved prompts where appropriate, and instructing models not to mimic protected styles or content.
- [all] Design a loading experience or generate in the background when generation takes time.
- [all] Describe the actual generation activity with specific reassuring progress feedback rather than a generic “Processing” message.
- [all] Describe generation failures plainly and provide a clear next step.
- [all] Offer meaningfully different generated variants when choice improves control.
- [all] Plan model and safety-policy updates, fine-tune and retest after base-model upgrades, and test updates for unexpected behavior.
- [all] Provide a voluntary, noninterrupting way to submit quick or detailed feedback on generated output and act on it promptly.
- [all] Separate model implementation from the UI so models and capabilities can evolve without destabilizing the experience.
- [all] Provide a good non-AI alternative when a generative feature is complementary and unavailable, declined, incompatible, offline, or constrained by battery state.
- [all] Use the `FoundationModels` framework when its on-device model availability and acceptable-use requirements fit the feature.

## [Text views](https://developer.apple.com/design/human-interface-guidelines/text-views)

- [macOS] Use `NSTextView` for multiline, styled, or editable text; use labels for small static text and text fields for single-line editable input.
- [macOS] Preserve legibility when combining fonts, colors, or alignment; adopt Dynamic Type and test accessibility options such as Bold Text.
- [macOS] Let people select and copy useful displayed text such as errors, serial numbers, and addresses.

## [Image wells](https://developer.apple.com/design/human-interface-guidelines/image-wells)

- [macOS] Use an editable `NSImageView` as an image well for editable image content.
- [macOS] Restore the default image when an image well requiring an image is cleared.
- [macOS] Make standard Copy and Paste menu items and keyboard shortcuts available for an image well.

## [Activity views](https://developer.apple.com/design/human-interface-guidelines/activity-views)

- [macOS] Use a Share button in a toolbar or a Share command in a context menu to expose macOS share extensions.
- [macOS] Give a macOS action extension recognizable elements of the app interface and include the app name.
- [macOS] Keep extension tasks to a few steps, identify their task with an SF Symbol or clear custom icon, and do not stack another modal view above the extension.
- [macOS] Continue time-consuming extension work in the background and let people inspect its status in the main app.

## [Notifications](https://developer.apple.com/design/human-interface-guidelines/notifications)

- [macOS] Obtain consent through `UNUserNotificationCenter` before sending notifications.
- [macOS] Send concise, valuable, glanceable notifications and never send duplicates for one event.
- [macOS] Exclude sensitive information from notification content and do not use notification copy to command in-app tasks.
- [macOS] Present errors in alerts, not notifications.
- [macOS] When the app is foregrounded, update a badge or subtly insert the new data in the current view instead of automatically showing a notification.
- [macOS] Write a short contextual notification title in title-style capitalization without ending punctuation; let the system show the app name when only a generic title is possible.
- [macOS] Write a succinct complete-sentence body in sentence case with proper punctuation, and let the system handle truncation.
- [macOS] Provide a generic, context-preserving hidden-preview body through `UNNotificationCategory.hiddenPreviewsBodyPlaceholder`.
- [macOS] Do not repeat the app name or app icon in notification content because the system already presents it.
- [macOS] Use `UNNotificationSound` only for short, distinctive, professionally produced notification sounds, and never make sound the only carrier of critical information.
- [macOS] Use `UNNotificationAction` and `UNNotificationCategory` for up to four short, title-case, outcome-specific actions that work without opening the app.
- [macOS] Prefer nondestructive notification actions and give each action an SF Symbol or custom interface icon.
- [macOS] Use the app badge only for unread-notification count, update it when notifications are addressed, and make important information discoverable in-app because badging can be disabled.
- [macOS] Do not mimic the system badge with a custom component.

## [Image views](https://developer.apple.com/design/human-interface-guidelines/image-views)

- [macOS] Use `NSImageView` when the image is display-only; make the image view editable as an image well when people must edit, copy, paste, drag, or clear the image.
- [macOS] Use an image button rather than an image view to make an image initiate an action.
- [macOS] Prefer SF Symbols or interface icons when representing an icon, and ensure legible contrast when overlaying text on an image.
- [macOS] Use consistent image sizes and prescale animated-sequence images to the view size to avoid scaling overhead.

## [Web views](https://developer.apple.com/design/human-interface-guidelines/web-views)

- [macOS] Use `WKWebView` only to provide brief website access in the app context; do not reproduce Safari as an in-app web browser.
- [macOS] Provide forward and back controls when a web view can visit multiple pages because navigation is not enabled by default.

## [Rating indicators](https://developer.apple.com/design/human-interface-guidelines/rating-indicators)

- [macOS] Use `NSLevelIndicator.Style.rating` to display a ranking with complete, equally spaced symbols; do not expect partial-symbol display.
- [macOS] Let people change a ranking inline rather than navigating to a separate editing screen.
- [macOS] Use a visually unambiguous custom symbol when replacing the standard star rating symbol.

## [Managing accounts](https://developer.apple.com/design/human-interface-guidelines/managing-accounts)

- [macOS] Require an account only when core functionality needs one, and let people use the app without an account whenever possible.
- [macOS] Prefer Sign in with Apple; otherwise prefer passkeys through `AuthenticationServices` and avoid passwords when possible.
- [macOS] Add two-factor authentication when passwords remain necessary.
- [macOS] Name the specific authentication method offered and do not offer an unavailable method or call account authentication a passcode.
- [macOS] Do not add a separate app opt-in for biometric authentication because people configure it at the system level.
- [macOS] Provide an obvious in-app account-deletion path or a direct website link, and make website and app deletion flows equivalently simple.
- [macOS] Delete accounts rather than merely deactivating them, comply with applicable deletion law, and revoke Sign in with Apple tokens through the Sign in with Apple REST API when required.
- [macOS] State when deletion will complete, notify people when it is finished, and offer scheduled deletion only in addition to an immediate option.
- [macOS] Explain that auto-renewable subscriptions continue until cancelled separately, explain refunds, and provide subscription-management information.

## [Ratings and reviews](https://developer.apple.com/design/human-interface-guidelines/ratings-and-reviews)

- [macOS] Request a rating only after meaningful engagement and at a natural break, never on first launch, during onboarding, or in the middle of an active task.
- [macOS] Wait for additional engagement before asking again and rely on the system limit of no more than three requests per app in 365 days.
- [macOS] Use StoreKit `RequestReviewAction` to request the system rating-and-review prompt instead of reproducing it.
- [macOS] Consider the trade-off between resetting a rating summary to emphasize current-version feedback and reducing the visible rating count.

## [Widgets](https://developer.apple.com/design/human-interface-guidelines/widgets)

- [macOS] Support only the widget families that fit the content: small, medium, large, or extra large on the Desktop and in Notification Center; do not offer extra-large portrait on macOS.
- [macOS] Design macOS widgets for `WidgetRenderingMode.fullColor` in Desktop and Notification Center and for `WidgetRenderingMode.vibrant` on the Desktop.
- [macOS] Use system fonts and SF Symbols, support Dynamic Type from Large through AX5, and never rasterize text.
- [macOS] Use semantic colors and light/dark asset variants; do not rely on color alone to convey meaning.
- [macOS] Use `ContainerRelativeShape()` to match the widget corner shape and responsive `View.padding(_:_:)` to adapt margins.
- [macOS] Start from 16-point widget margins, use 11-point margins for tighter groupings, and reduce margins responsively on the Desktop when needed.
- [macOS] Keep a widget glanceable, show only purpose-related information, and limit interaction to simple actions rather than app-like complexity.
- [macOS] Deep-link a widget interaction to the relevant part of the app.
- [macOS] Use `TimelineProvider` and `WidgetFamily` to schedule periodic updates; do not treat widgets as real-time displays.

## [Controls](https://developer.apple.com/design/human-interface-guidelines/controls)

- [macOS] Expose only high-value controls that help people without launching the app, and update their state when interaction, completion, or a push update changes it.
- [macOS] Use an SF Symbol or clear custom symbol that communicates the action when title or value is unavailable, and provide distinguishable on and off states.
- [macOS] Animate a toggle’s state transition and animate continuously only for the duration of an ongoing action.
- [macOS] Prompt for first-add configuration with `ControlWidgetConfiguration.promptsForUserConfiguration()` when configuration is needed.
- [macOS] Use `View.controlWidgetActionHint(_:)` to supply an action hint where appropriate.
- [macOS] Redact sensitive control title or value on the locked device and require authentication through `IntentAuthenticationPolicy` for security-sensitive actions.

## [Status bars](https://developer.apple.com/design/human-interface-guidelines/status-bars)

- [macOS] Do not apply the Status bars component guidance to macOS because that component is unsupported on macOS.

## [Sign in with Apple](https://developer.apple.com/design/human-interface-guidelines/sign-in-with-apple)

- [macOS] Let people explore before requiring sign-in, make Sign in with Apple at least as prominent as competing sign-in choices, and request only required information.
- [macOS] State how collected information will be used, distinguish optional from required information, respect private-relay addresses, and support linking existing accounts.
- [macOS] Use `ASAuthorizationAppleIDButton` from `AuthenticationServices` to obtain the approved appearance, localized title, VoiceOver support, and proportional scaling.
- [macOS] Make a Sign in with Apple button at least 140 pt wide and 30 pt high, with a margin at least one tenth of its height.
- [macOS] Set `ASAuthorizationAppleIDButton.cornerRadius` only to match the surrounding interface style.
- [macOS] Use a white button on dark backgrounds, a white outlined button on light backgrounds, or a black button on light backgrounds.
- [macOS] If a custom button is necessary, use only Apple-provided logo artwork, preserve it unmodified, use black or white logo and title, preserve capitalization, and retain the specified title and edge proportions.

## [Eyes](https://developer.apple.com/design/human-interface-guidelines/eyes)

- [macOS] Do not apply the Eyes component guidance to macOS because that component is unsupported on macOS.

## Contradictions with pre-2025 practice

- [all] Do not surface a raw model-confidence percentage as the default explanation of a result; current guidance prefers rank order, familiar likelihood concepts, or numerical confidence only when the result is inherently statistical.
- [all] Do not treat a model correction as a one-way repair; current guidance requires immediate, persistent correction and a way to undo or correct the correction.
- [all] Do not use generic AI progress copy such as “Processing…” when specific feedback can state the actual generation activity and reduce uncertainty.
- [all] Do not leave generated output without nearby Edit, Undo, Retry, or Adjust affordances; current generative-AI guidance makes visible human refinement part of the interaction.
- [all] Do not silently substitute AI for a complementary non-AI feature when it is unavailable, declined, offline, incompatible, or battery-constrained; provide a good non-AI alternative where possible.
- [all] Do not present a generic account “Sign In” label when a specific authentication method is available; current account guidance requires naming the method.
- [macOS] Do not create status-bar or eye-gaze UI by borrowing the iOS or visionOS component guidance; the current pages explicitly exclude macOS.

## Coverage audit

- Covered — [Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility) — `foundations.md`.
- Missing — [Action button](https://developer.apple.com/design/human-interface-guidelines/action-button) — no notes file covers this page.
- Missing — [Action sheets](https://developer.apple.com/design/human-interface-guidelines/action-sheets) — no notes file covers this page.
- Missing — [Activity rings](https://developer.apple.com/design/human-interface-guidelines/activity-rings) — no notes file covers this page.
- Covered — [Activity views](https://developer.apple.com/design/human-interface-guidelines/activity-views) — `gaps.md`.
- Missing — [AirPlay](https://developer.apple.com/design/human-interface-guidelines/airplay) — no notes file covers this page.
- Covered — [Alerts](https://developer.apple.com/design/human-interface-guidelines/alerts) — `components-layout.md`.
- Missing — [Always On](https://developer.apple.com/design/human-interface-guidelines/always-on) — no notes file covers this page.
- Missing — [App Clips](https://developer.apple.com/design/human-interface-guidelines/app-clips) — no notes file covers this page.
- Covered — [App icons](https://developer.apple.com/design/human-interface-guidelines/app-icons) — `foundations.md`.
- Missing — [App Shortcuts](https://developer.apple.com/design/human-interface-guidelines/app-shortcuts) — no notes file covers this page.
- Missing — [Apple Pay](https://developer.apple.com/design/human-interface-guidelines/apple-pay) — no notes file covers this page.
- Missing — [Apple Pencil and Scribble](https://developer.apple.com/design/human-interface-guidelines/apple-pencil-and-scribble) — no notes file covers this page.
- Missing — [Augmented reality](https://developer.apple.com/design/human-interface-guidelines/augmented-reality) — no notes file covers this page.
- Covered — [Boxes](https://developer.apple.com/design/human-interface-guidelines/boxes) — `components-layout.md`.
- Covered — [Branding](https://developer.apple.com/design/human-interface-guidelines/branding) — `foundations.md`.
- Covered — [Buttons](https://developer.apple.com/design/human-interface-guidelines/buttons) — `components-controls.md`.
- Missing — [Camera Control](https://developer.apple.com/design/human-interface-guidelines/camera-control) — no notes file covers this page.
- Missing — [CareKit](https://developer.apple.com/design/human-interface-guidelines/carekit) — no notes file covers this page.
- Missing — [CarPlay](https://developer.apple.com/design/human-interface-guidelines/carplay) — no notes file covers this page.
- Missing — [Charting data](https://developer.apple.com/design/human-interface-guidelines/charting-data) — no notes file covers this page.
- Covered — [Charts](https://developer.apple.com/design/human-interface-guidelines/charts) — `patterns.md`.
- Covered — [Collaboration and sharing](https://developer.apple.com/design/human-interface-guidelines/collaboration-and-sharing) — `patterns.md`.
- Covered — [Collections](https://developer.apple.com/design/human-interface-guidelines/collections) — `components-layout.md`.
- Covered — [Color](https://developer.apple.com/design/human-interface-guidelines/color) — `read-directly.md`.
- Covered — [Color wells](https://developer.apple.com/design/human-interface-guidelines/color-wells) — `components-controls.md`.
- Covered — [Column views](https://developer.apple.com/design/human-interface-guidelines/column-views) — `components-layout.md`.
- Covered — [Combo boxes](https://developer.apple.com/design/human-interface-guidelines/combo-boxes) — `components-controls.md`.
- Missing — [Complications](https://developer.apple.com/design/human-interface-guidelines/complications) — no notes file covers this page.
- Missing — [Components](https://developer.apple.com/design/human-interface-guidelines/components) — no notes file covers this page.
- Missing — [Content](https://developer.apple.com/design/human-interface-guidelines/content) — no notes file covers this page.
- Covered — [Context menus](https://developer.apple.com/design/human-interface-guidelines/context-menus) — `components-controls.md`.
- Covered — [Controls](https://developer.apple.com/design/human-interface-guidelines/controls) — `gaps.md`.
- Covered — [Dark Mode](https://developer.apple.com/design/human-interface-guidelines/dark-mode) — `foundations.md`.
- Missing — [Design principles](https://developer.apple.com/design/human-interface-guidelines/design-principles) — no notes file covers this page.
- Missing — [Designing for games](https://developer.apple.com/design/human-interface-guidelines/designing-for-games) — no notes file covers this page.
- Missing — [Designing for iOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-ios) — no notes file covers this page.
- Missing — [Designing for iPadOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-ipados) — no notes file covers this page.
- Covered — [Designing for macOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-macos) — `read-directly.md`.
- Missing — [Designing for tvOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-tvos) — no notes file covers this page.
- Missing — [Designing for visionOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-visionos) — no notes file covers this page.
- Missing — [Designing for watchOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-watchos) — no notes file covers this page.
- Missing — [Digit entry views](https://developer.apple.com/design/human-interface-guidelines/digit-entry-views) — no notes file covers this page.
- Missing — [Digital Crown](https://developer.apple.com/design/human-interface-guidelines/digital-crown) — no notes file covers this page.
- Covered — [Disclosure controls](https://developer.apple.com/design/human-interface-guidelines/disclosure-controls) — `components-layout.md`.
- Covered — [Dock menus](https://developer.apple.com/design/human-interface-guidelines/dock-menus) — `components-controls.md`.
- Covered — [Drag and drop](https://developer.apple.com/design/human-interface-guidelines/drag-and-drop) — `patterns.md`.
- Covered — [Edit menus](https://developer.apple.com/design/human-interface-guidelines/edit-menus) — `components-controls.md`.
- Covered — [Entering data](https://developer.apple.com/design/human-interface-guidelines/entering-data) — `patterns.md`.
- Covered — [Eyes](https://developer.apple.com/design/human-interface-guidelines/eyes) — `gaps.md`.
- Covered — [Feedback](https://developer.apple.com/design/human-interface-guidelines/feedback) — `foundations.md`.
- Covered — [File management](https://developer.apple.com/design/human-interface-guidelines/file-management) — `patterns.md`.
- Missing — [Focus and selection](https://developer.apple.com/design/human-interface-guidelines/focus-and-selection) — no notes file covers this page.
- Missing — [Foundations](https://developer.apple.com/design/human-interface-guidelines/foundations) — no notes file covers this page.
- Missing — [Game Center](https://developer.apple.com/design/human-interface-guidelines/game-center) — no notes file covers this page.
- Missing — [Game controls](https://developer.apple.com/design/human-interface-guidelines/game-controls) — no notes file covers this page.
- Covered — [Gauges](https://developer.apple.com/design/human-interface-guidelines/gauges) — `components-controls.md`.
- Covered — [Generative AI](https://developer.apple.com/design/human-interface-guidelines/generative-ai) — `gaps.md`.
- Missing — [Gestures](https://developer.apple.com/design/human-interface-guidelines/gestures) — no notes file covers this page.
- Missing — [Getting started](https://developer.apple.com/design/human-interface-guidelines/getting-started) — no notes file covers this page.
- Covered — [Going full screen](https://developer.apple.com/design/human-interface-guidelines/going-full-screen) — `patterns.md`.
- Missing — [Gyroscope and accelerometer](https://developer.apple.com/design/human-interface-guidelines/gyro-and-accelerometer) — no notes file covers this page.
- Missing — [HealthKit](https://developer.apple.com/design/human-interface-guidelines/healthkit) — no notes file covers this page.
- Missing — [Home Screen quick actions](https://developer.apple.com/design/human-interface-guidelines/home-screen-quick-actions) — no notes file covers this page.
- Missing — [HomeKit](https://developer.apple.com/design/human-interface-guidelines/homekit) — no notes file covers this page.
- Missing — [Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines/human-interface-guidelines) — no notes file covers this page.
- Missing — [iCloud](https://developer.apple.com/design/human-interface-guidelines/icloud) — no notes file covers this page.
- Covered — [Icons](https://developer.apple.com/design/human-interface-guidelines/icons) — `foundations.md`.
- Missing — [ID Verifier](https://developer.apple.com/design/human-interface-guidelines/id-verifier) — no notes file covers this page.
- Covered — [Image views](https://developer.apple.com/design/human-interface-guidelines/image-views) — `gaps.md`.
- Covered — [Image wells](https://developer.apple.com/design/human-interface-guidelines/image-wells) — `gaps.md`.
- Covered — [Images](https://developer.apple.com/design/human-interface-guidelines/images) — `foundations.md`.
- Missing — [iMessage apps and stickers](https://developer.apple.com/design/human-interface-guidelines/imessage-apps-and-stickers) — no notes file covers this page.
- Missing — [Immersive experiences](https://developer.apple.com/design/human-interface-guidelines/immersive-experiences) — no notes file covers this page.
- Missing — [In-app purchase](https://developer.apple.com/design/human-interface-guidelines/in-app-purchase) — no notes file covers this page.
- Covered — [Inclusion](https://developer.apple.com/design/human-interface-guidelines/inclusion) — `foundations.md`.
- Missing — [Inputs](https://developer.apple.com/design/human-interface-guidelines/inputs) — no notes file covers this page.
- Covered — [Keyboards](https://developer.apple.com/design/human-interface-guidelines/keyboards) — `components-controls.md`.
- Covered — [Labels](https://developer.apple.com/design/human-interface-guidelines/labels) — `components-layout.md`.
- Covered — [Launching](https://developer.apple.com/design/human-interface-guidelines/launching) — `foundations.md`.
- Covered — [Layout](https://developer.apple.com/design/human-interface-guidelines/layout) — `read-directly.md`.
- Missing — [Layout and organization](https://developer.apple.com/design/human-interface-guidelines/layout-and-organization) — no notes file covers this page.
- Covered — [Lists and tables](https://developer.apple.com/design/human-interface-guidelines/lists-and-tables) — `components-layout.md`.
- Missing — [Live Activities](https://developer.apple.com/design/human-interface-guidelines/live-activities) — no notes file covers this page.
- Missing — [Live Photos](https://developer.apple.com/design/human-interface-guidelines/live-photos) — no notes file covers this page.
- Missing — [Live-viewing apps](https://developer.apple.com/design/human-interface-guidelines/live-viewing-apps) — no notes file covers this page.
- Covered — [Loading](https://developer.apple.com/design/human-interface-guidelines/loading) — `foundations.md`.
- Missing — [Lockups](https://developer.apple.com/design/human-interface-guidelines/lockups) — no notes file covers this page.
- Missing — [Mac Catalyst](https://developer.apple.com/design/human-interface-guidelines/mac-catalyst) — no notes file covers this page.
- Covered — [Machine learning](https://developer.apple.com/design/human-interface-guidelines/machine-learning) — `gaps.md`.
- Covered — [Managing accounts](https://developer.apple.com/design/human-interface-guidelines/managing-accounts) — `gaps.md`.
- Covered — [Managing notifications](https://developer.apple.com/design/human-interface-guidelines/managing-notifications) — `patterns.md`.
- Missing — [Maps](https://developer.apple.com/design/human-interface-guidelines/maps) — no notes file covers this page.
- Covered — [Materials](https://developer.apple.com/design/human-interface-guidelines/materials) — `read-directly.md`.
- Covered — [Menus](https://developer.apple.com/design/human-interface-guidelines/menus) — `components-controls.md`.
- Missing — [Menus and actions](https://developer.apple.com/design/human-interface-guidelines/menus-and-actions) — no notes file covers this page.
- Covered — [Modality](https://developer.apple.com/design/human-interface-guidelines/modality) — `components-layout.md`.
- Covered — [Motion](https://developer.apple.com/design/human-interface-guidelines/motion) — `foundations.md`.
- Covered — [Multitasking](https://developer.apple.com/design/human-interface-guidelines/multitasking) — `patterns.md`.
- Missing — [Navigation and search](https://developer.apple.com/design/human-interface-guidelines/navigation-and-search) — no notes file covers this page.
- Missing — [Nearby interactions](https://developer.apple.com/design/human-interface-guidelines/nearby-interactions) — no notes file covers this page.
- Missing — [NFC](https://developer.apple.com/design/human-interface-guidelines/nfc) — no notes file covers this page.
- Covered — [Notifications](https://developer.apple.com/design/human-interface-guidelines/notifications) — `gaps.md`.
- Covered — [Offering help](https://developer.apple.com/design/human-interface-guidelines/offering-help) — `patterns.md`.
- Covered — [Onboarding](https://developer.apple.com/design/human-interface-guidelines/onboarding) — `patterns.md`.
- Missing — [Ornaments](https://developer.apple.com/design/human-interface-guidelines/ornaments) — no notes file covers this page.
- Covered — [Outline views](https://developer.apple.com/design/human-interface-guidelines/outline-views) — `components-layout.md`.
- Missing — [Page controls](https://developer.apple.com/design/human-interface-guidelines/page-controls) — no notes file covers this page.
- Covered — [Panels](https://developer.apple.com/design/human-interface-guidelines/panels) — `components-layout.md`.
- Covered — [Path controls](https://developer.apple.com/design/human-interface-guidelines/path-controls) — `components-controls.md`.
- Missing — [Patterns](https://developer.apple.com/design/human-interface-guidelines/patterns) — no notes file covers this page.
- Missing — [Photo editing](https://developer.apple.com/design/human-interface-guidelines/photo-editing) — no notes file covers this page.
- Covered — [Pickers](https://developer.apple.com/design/human-interface-guidelines/pickers) — `components-controls.md`.
- Missing — [Playing audio](https://developer.apple.com/design/human-interface-guidelines/playing-audio) — no notes file covers this page.
- Missing — [Playing haptics](https://developer.apple.com/design/human-interface-guidelines/playing-haptics) — no notes file covers this page.
- Missing — [Playing video](https://developer.apple.com/design/human-interface-guidelines/playing-video) — no notes file covers this page.
- Covered — [Pointing devices](https://developer.apple.com/design/human-interface-guidelines/pointing-devices) — `patterns.md`.
- Covered — [Pop-up buttons](https://developer.apple.com/design/human-interface-guidelines/pop-up-buttons) — `components-controls.md`.
- Covered — [Popovers](https://developer.apple.com/design/human-interface-guidelines/popovers) — `components-layout.md`.
- Missing — [Presentation](https://developer.apple.com/design/human-interface-guidelines/presentation) — no notes file covers this page.
- Covered — [Printing](https://developer.apple.com/design/human-interface-guidelines/printing) — `patterns.md`.
- Covered — [Privacy](https://developer.apple.com/design/human-interface-guidelines/privacy) — `patterns.md`.
- Covered — [Progress indicators](https://developer.apple.com/design/human-interface-guidelines/progress-indicators) — `components-controls.md`.
- Covered — [Pull-down buttons](https://developer.apple.com/design/human-interface-guidelines/pull-down-buttons) — `components-controls.md`.
- Covered — [Rating indicators](https://developer.apple.com/design/human-interface-guidelines/rating-indicators) — `gaps.md`.
- Covered — [Ratings and reviews](https://developer.apple.com/design/human-interface-guidelines/ratings-and-reviews) — `gaps.md`.
- Missing — [Remotes](https://developer.apple.com/design/human-interface-guidelines/remotes) — no notes file covers this page.
- Missing — [ResearchKit](https://developer.apple.com/design/human-interface-guidelines/researchkit) — no notes file covers this page.
- Covered — [Right to left](https://developer.apple.com/design/human-interface-guidelines/right-to-left) — `foundations.md`.
- Covered — [Scroll views](https://developer.apple.com/design/human-interface-guidelines/scroll-views) — `components-layout.md`.
- Covered — [Search fields](https://developer.apple.com/design/human-interface-guidelines/search-fields) — `components-controls.md`.
- Covered — [Searching](https://developer.apple.com/design/human-interface-guidelines/searching) — `patterns.md`.
- Covered — [Segmented controls](https://developer.apple.com/design/human-interface-guidelines/segmented-controls) — `components-controls.md`.
- Missing — [Selection and input](https://developer.apple.com/design/human-interface-guidelines/selection-and-input) — no notes file covers this page.
- Covered — [Settings](https://developer.apple.com/design/human-interface-guidelines/settings) — `patterns.md`.
- Covered — [SF Symbols](https://developer.apple.com/design/human-interface-guidelines/sf-symbols) — `foundations.md`.
- Missing — [SharePlay](https://developer.apple.com/design/human-interface-guidelines/shareplay) — no notes file covers this page.
- Missing — [ShazamKit](https://developer.apple.com/design/human-interface-guidelines/shazamkit) — no notes file covers this page.
- Covered — [Sheets](https://developer.apple.com/design/human-interface-guidelines/sheets) — `components-layout.md`.
- Covered — [Sidebars](https://developer.apple.com/design/human-interface-guidelines/sidebars) — `components-layout.md`.
- Covered — [Sign in with Apple](https://developer.apple.com/design/human-interface-guidelines/sign-in-with-apple) — `gaps.md`.
- Missing — [Siri](https://developer.apple.com/design/human-interface-guidelines/siri) — no notes file covers this page.
- Covered — [Sliders](https://developer.apple.com/design/human-interface-guidelines/sliders) — `components-controls.md`.
- Missing — [Snippets](https://developer.apple.com/design/human-interface-guidelines/snippets) — no notes file covers this page.
- Missing — [Spatial layout](https://developer.apple.com/design/human-interface-guidelines/spatial-layout) — no notes file covers this page.
- Covered — [Split views](https://developer.apple.com/design/human-interface-guidelines/split-views) — `components-layout.md`.
- Missing — [Status](https://developer.apple.com/design/human-interface-guidelines/status) — no notes file covers this page.
- Covered — [Status bars](https://developer.apple.com/design/human-interface-guidelines/status-bars) — `gaps.md`.
- Covered — [Steppers](https://developer.apple.com/design/human-interface-guidelines/steppers) — `components-controls.md`.
- Missing — [System experiences](https://developer.apple.com/design/human-interface-guidelines/system-experiences) — no notes file covers this page.
- Missing — [Tab bars](https://developer.apple.com/design/human-interface-guidelines/tab-bars) — no notes file covers this page.
- Covered — [Tab views](https://developer.apple.com/design/human-interface-guidelines/tab-views) — `components-layout.md`.
- Missing — [Tap to Pay on iPhone](https://developer.apple.com/design/human-interface-guidelines/tap-to-pay-on-iphone) — no notes file covers this page.
- Missing — [Technologies](https://developer.apple.com/design/human-interface-guidelines/technologies) — no notes file covers this page.
- Covered — [Text fields](https://developer.apple.com/design/human-interface-guidelines/text-fields) — `components-controls.md`.
- Covered — [Text views](https://developer.apple.com/design/human-interface-guidelines/text-views) — `gaps.md`.
- Covered — [The menu bar](https://developer.apple.com/design/human-interface-guidelines/the-menu-bar) — `components-controls.md`.
- Covered — [Toggles](https://developer.apple.com/design/human-interface-guidelines/toggles) — `components-controls.md`.
- Covered — [Token fields](https://developer.apple.com/design/human-interface-guidelines/token-fields) — `components-controls.md`.
- Covered — [Toolbars](https://developer.apple.com/design/human-interface-guidelines/toolbars) — `components-layout.md`.
- Missing — [Top Shelf](https://developer.apple.com/design/human-interface-guidelines/top-shelf) — no notes file covers this page.
- Covered — [Typography](https://developer.apple.com/design/human-interface-guidelines/typography) — `read-directly.md`.
- Covered — [Undo and redo](https://developer.apple.com/design/human-interface-guidelines/undo-and-redo) — `patterns.md`.
- Missing — [Virtual keyboards](https://developer.apple.com/design/human-interface-guidelines/virtual-keyboards) — no notes file covers this page.
- Missing — [VoiceOver](https://developer.apple.com/design/human-interface-guidelines/voiceover) — no notes file covers this page.
- Missing — [Wallet](https://developer.apple.com/design/human-interface-guidelines/wallet) — no notes file covers this page.
- Missing — [Watch faces](https://developer.apple.com/design/human-interface-guidelines/watch-faces) — no notes file covers this page.
- Covered — [Web views](https://developer.apple.com/design/human-interface-guidelines/web-views) — `gaps.md`.
- Covered — [Widgets](https://developer.apple.com/design/human-interface-guidelines/widgets) — `gaps.md`.
- Covered — [Windows](https://developer.apple.com/design/human-interface-guidelines/windows) — `components-layout.md`.
- Missing — [Workouts](https://developer.apple.com/design/human-interface-guidelines/workouts) — no notes file covers this page.
- Covered — [Writing](https://developer.apple.com/design/human-interface-guidelines/writing) — `foundations.md`.
