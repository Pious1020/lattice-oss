# HIG foundations rules

## [Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility)

### General
- [all] Make every interface intuitive by using familiar, consistent interactions that make tasks straightforward.
- [all] Make every interface perceivable by communicating information through more than one sensory method.
- [all] Make every interface adaptable by supporting system accessibility features and user personalization.
- [all] Audit the interface with Accessibility Inspector and fix every issue it reports. API/tool: `Accessibility Inspector`.
- [all] Evaluate and declare supported Accessibility Nutrition Labels accurately in App Store Connect.

### Vision
- [all] Let people enlarge text and icons to at least 200 percent, using custom UI or Dynamic Type where available.
- [macOS] Use 13 pt as the default custom text size and never go below 10 pt.
- [all] Increase custom-font sizes above the recommended sizes when using thin font weights.
- [all] Verify foreground text and icon contrast with a standard WCAG or APCA contrast calculator.
- [all] Meet at least WCAG Level AA contrast: 4.5:1 for text up to 17 pt, 3:1 for text at 18 pt, and 3:1 for bold text of any size.
- [all] If the default palette misses the minimum contrast ratio, supply a conforming high-contrast palette when Increase Contrast is enabled.
- [all] Check every minimum contrast ratio in both light and dark appearances.
- [all] Prefer system-defined colors whose accessible variants respond to Increase Contrast and light/dark appearance.
- [all] Never use color as the only indicator of function or state; add a distinct shape, icon, or other visual indicator.
- [all] Avoid relying on red–green or blue–orange differentiation.
- [all] Let people customize color schemes such as chart colors when color differentiation is central to the experience.
- [all] Describe every relevant interface element and piece of content for VoiceOver.

### Hearing
- [all] Never communicate dialogue or crucial information through audio alone.
- [all] Provide synchronized captions as the textual equivalent of audible information in video or audio-only content.
- [all] Provide subtitles for live onscreen dialogue in the person’s preferred language.
- [all] Provide audio descriptions that narrate important visual-only information during natural pauses.
- [all] Provide complete transcripts covering both audible and visual information for long-form media.
- [all] Let people customize the visual presentation of captions, subtitles, and other text alternatives.
- [all] Pair information-bearing audio cues such as success chimes and error sounds with another perceivable cue; use haptics where the Mac hardware and app experience support them.
- [all] Add visual direction indicators whenever audio guides a person toward a specific offscreen or onscreen action.

### Mobility and speech
- [macOS] Size controls at 28x28 pt by default and never below 20x20 pt.
- [all] Add about 12 points of padding around controls with a bezel.
- [all] Add about 24 points of padding around the visible edges of controls without a bezel.
- [all] Use the simplest gesture possible for frequent interactions and avoid custom multifinger and multihand gestures.
- [all] Provide an onscreen control for every core action exposed through a gesture.
- [all] Label interface elements so Voice Control can identify and operate them. API/reference: `Voice Control` accessibility support.
- [all] Integrate important repetitive tasks with Siri and Shortcuts when those tasks are suitable for automation.
- [macOS] Support VoiceOver, Full Keyboard Access, Pointer Control, and Switch Control, and verify them through hands-on testing.
- [all] Make every interface element operated by assistive technology appropriately labeled.
- [all] Let people navigate and operate the complete app using only the keyboard.
- [all] Never override a system-defined accessibility or keyboard shortcut.
- [all] Verify that every selectable action is reachable with Switch Control.

### Cognitive
- [all] Keep actions simple, intuitive, easy to remember, and consistent.
- [all] Prefer familiar system gestures and behaviors over custom interactions people must learn.
- [all] Avoid auto-dismissing views and controls on a timer; provide an explicit dismissal action.
- [all] Never autoplay audio or video without discoverable start and stop controls.
- [all] Provide a global setting to opt out of all autoplay when the app contains recurring autoplay media.
- [all] Honor the system Dim Flashing Lights setting for video playback. API/reference: Media Accessibility flashing-lights support.
- [all] Honor Reduce Motion by reducing automatic and repetitive zooming, scaling, blinking, and peripheral motion.
- [all] Tighten animation springs to reduce bounce when Reduce Motion is enabled.
- [all] Track gesture-driven animations directly with the gesture when Reduce Motion is enabled.
- [all] Avoid animated depth changes in z-axis layers when Reduce Motion is enabled.
- [all] Replace x-, y-, and z-axis transitions with fades when Reduce Motion is enabled.
- [all] Avoid animations into and out of blur when Reduce Motion is enabled.

## [Dark Mode](https://developer.apple.com/design/human-interface-guidelines/dark-mode)

- [macOS] Respect the systemwide appearance choice; do not add an app-specific light/dark appearance setting.
- [macOS] Render correctly in both light and dark appearances, including when Auto changes appearance while the app is running.
- [macOS] Test legibility in light and dark appearances with Increase Contrast and Reduce Transparency enabled separately and together.
- [all] Use a permanently dark interface only in a rare experience, such as immersive media, where darkness directly helps the content recede.
- [all] Do not produce dark colors by mechanically inverting light colors; specify semantic or intentional appearance variants.
- [macOS] Use adaptive semantic colors such as `NSColor.labelColor` and `NSColor.controlColor`.
- [macOS] Put every necessary custom color in an Xcode Color Set with explicit bright and dim variants.
- [all] Never hard-code a color value that cannot adapt to appearance.
- [all] Keep foreground/background contrast at or above 4.5:1 in every appearance.
- [all] Target 7:1 contrast for custom foreground/background colors, especially for small text.
- [all] Slightly darken a content image’s white background when needed to prevent it from glowing in Dark Mode.
- [all] Prefer SF Symbols for interface icons and tint them with dynamic colors or vibrancy.
- [all] Supply separate light and dark interface-icon assets when one asset cannot maintain edge contrast in both appearances.
- [all] Reuse one full-color image only after verifying it works in both appearances; otherwise provide named light and dark variants in an asset catalog.
- [macOS] Use the system-provided primary, secondary, tertiary, and quaternary label colors for label text.
- [macOS] Use system text fields and text views rather than custom-drawing text so vibrancy and background changes remain legible.
- [macOS] Add transparency to a custom component background only when the component has a visible background or bezel and is in a neutral, non-color state.
- [macOS] Do not add transparency to a custom component in a color-signifying state, because desktop tinting can change that color.

## [SF Symbols](https://developer.apple.com/design/human-interface-guidelines/sf-symbols)

### Selection and rendering
- [all] Check every chosen symbol and feature against the minimum macOS version because yearly additions are unavailable on earlier systems.
- [all] Never use an SF Symbol, or a confusingly similar image, in an app icon, logo, or other trademarked use.
- [all] Choose monochrome rendering only when one color should apply to every symbol layer.
- [all] Choose hierarchical rendering when one color with layer-specific opacity should communicate visual hierarchy and depth.
- [all] Choose palette rendering when two or more explicit colors should map to layers.
- [all] Choose multicolor rendering only when intrinsic colors strengthen meaning, such as red for data loss.
- [all] Use system-provided symbol colors so accessibility accommodations, vibrancy, and Dark Mode adapt automatically. API: SwiftUI `Image.renderingMode(_:)`.
- [all] Test each symbol’s rendering mode at every actual size and against every actual background; override automatic rendering when another mode is more legible.
- [all] Use SF Symbols 7 gradients only where a single-source linear gradient remains clear; prefer larger symbol sizes for gradient rendering.
- [all] Use variable color only for a characteristic that changes between zero and 100 percent, such as capacity or strength.
- [all] Never use variable color to communicate depth; use hierarchical rendering for depth.
- [all] Match a symbol’s weight to adjacent San Francisco text unless intentional emphasis requires a mismatch.
- [all] Choose small, medium, or large symbol scale to adjust emphasis without breaking text-weight matching. APIs: SwiftUI `View.imageScale(_:)`; AppKit `NSImage.SymbolConfiguration`.
- [all] Prefer outline symbols beside text in toolbars and lists.
- [all] Use an enclosing square or circle when it materially improves legibility at small sizes.
- [all] Use a fill variant when added visual emphasis or selection is the intended meaning.
- [all] Let the containing system view choose outline or fill when it already provides the appropriate variant.
- [all] Use language- and script-specific symbol variants and verify they change with device language.

### Animation
- [all] Use `SymbolEffect` animations only to communicate an idea, response, status change, or ongoing activity. API: Symbols framework `SymbolEffect`.
- [all] Use Appear to bring a symbol gradually into view and Disappear to recede it gradually.
- [all] Use Bounce for a brief, one-shot indication that an action occurred or needs to occur.
- [all] Use Scale only when a persistent size change should draw attention to a selection or acknowledge a choice.
- [all] Use Pulse for ongoing activity and stop the continuous pulse when the activity’s condition ends.
- [all] Use Variable Color animation for progress or ongoing playback, connection, or broadcast state.
- [all] Use Replace down-up for an ordinary state change, up-up for a state change with forward progression, and off-up when the next state or action needs emphasis.
- [all] Use Magic Replace for related shapes and accept down-up as the fallback for unrelated symbols unless an intentional custom fallback direction is required.
- [all] Use Wiggle only to highlight a change or overlooked call to action, or to reinforce directional meaning.
- [all] Use Breathe for an ongoing status whose living quality benefits from combined opacity and size change; use Pulse when opacity alone is sufficient.
- [all] Use Rotate only when rotation indicates progress or imitates the represented real-world behavior.
- [all] Use SF Symbols 7 Draw On or Draw Off to convey path-based progress or reinforce a symbol’s directional meaning.
- [all] Limit simultaneous and repeated symbol animations so they do not overwhelm or distract.
- [all] Verify that every symbol animation has one clear communicative purpose and cannot be misinterpreted in combination with other animations.
- [all] Make symbol-animation tone consistent with the app’s brand voice.

### Custom symbols
- [all] Start a custom symbol from the closest SF Symbols template and match the system set’s detail, optical weight, alignment, position, and perspective.
- [all] Make every custom symbol simple, recognizable, inclusive, and directly related to its action or content.
- [all] Use negative side margins only when needed for optical horizontal alignment and name them with the documented configuration pattern, such as `left-margin-Regular-M`.
- [all] Annotate layers in the SF Symbols app before animating a custom symbol by layer.
- [all] Set variable-color Z-order and front-to-back or back-to-front direction intentionally.
- [all] Group related layers when they must animate as one unit.
- [all] Test every custom symbol with all animation presets it may encounter.
- [all] Draw whole shapes plus erase layers where needed so custom-symbol animations retain complete layer information.
- [all] Do not bake common enclosures or badges into a custom symbol; use the SF Symbols component library.
- [all] Give every custom symbol an alternative text label for VoiceOver.
- [all] Never reproduce an Apple product in a custom symbol.
- [all] Never customize an SF Symbol that the SF Symbols app identifies as an Apple feature or product.

## [Icons](https://developer.apple.com/design/human-interface-guidelines/icons)

### Interface icons
- [all] Make every interface icon express one recognizable concept with a highly simplified design.
- [all] Use a familiar, universal metaphor directly related to the action or represented content.
- [all] Keep custom and system icons consistent in size, detail, stroke weight, and perspective.
- [all] Adjust icon dimensions for optical weight instead of forcing unlike shapes into identical geometric bounds.
- [all] Match icon and adjacent-text weights unless one is intentionally emphasized.
- [all] Add small amounts of asset padding when needed to optically center an asymmetric icon.
- [all] Do not supply selected and unselected assets for an icon in a standard toolbar, tab bar, or button unless the system treatment is insufficient.
- [all] Use gender-neutral human figures and avoid culture- or language-specific metaphors that are not localized.
- [all] Put text in an icon only when the character itself is essential to meaning.
- [all] Localize every individual character used in an icon.
- [all] Represent a passage of text abstractly and provide a flipped RTL version.
- [all] Create custom interface icons as vector PDF or SVG assets; if PNG is unavoidable, provide every required resolution.
- [all] Give every custom interface icon an alternative text label for VoiceOver.
- [all] Do not draw a replica of Apple hardware; use Apple Design Resources or an allowed SF Symbol when Apple hardware must appear.

### Standard action symbols
- [all] Represent Cut with `scissors`.
- [all] Represent Copy with `document.on.document`.
- [all] Represent Paste with `document.on.clipboard`.
- [all] Represent Done with `checkmark`.
- [all] Represent Cancel or Deselect with `xmark`.
- [all] Represent Delete with `trash`.
- [all] Represent Undo with `arrow.uturn.backward` and Redo with `arrow.uturn.forward`.
- [all] Represent Compose with `square.and.pencil`, Duplicate with `plus.square.on.square`, and Rename with `pencil`.
- [all] Represent Move To with `folder`, Attach with `paperclip`, Add with `plus`, and More with `ellipsis`.
- [all] Represent Select with `checkmark.circle`.
- [all] Represent Superscript with `textformat.superscript`, Subscript with `textformat.subscript`, Bold with `bold`, Italic with `italic`, and Underline with `underline`.
- [all] Represent text alignment with `text.alignleft`, `text.aligncenter`, `text.justify`, and `text.alignright` according to the actual alignment.
- [all] Represent Search with `magnifyingglass`, Find with `text.page.badge.magnifyingglass`, and Filter with `line.3.horizontal.decrease`.
- [all] Represent Share with `square.and.arrow.up` and Print with `printer`.
- [all] Represent Account with `person.crop.circle`.
- [all] Represent Dislike with `hand.thumbsdown` and Like with `hand.thumbsup`.
- [all] Represent Bring to Front with `square.3.layers.3d.top.filled`, Send to Back with `square.3.layers.3d.bottom.filled`, Bring Forward with `square.2.layers.3d.top.filled`, and Send Backward with `square.2.layers.3d.bottom.filled`.
- [all] Represent Alarm with `alarm`, Archive with `archivebox`, and Calendar with `calendar`.
- [all] Do not imply that the HIG designates an SF Symbol for Save, Close, Folder, Find and Replace, Find Next, Find Previous, Use Selection for Find, Export, User, or Profile; the current standard-icons table leaves these mappings blank.

### macOS document icons
- [macOS] Let macOS synthesize a document icon from the app icon and extension when a custom document-type icon adds no useful distinction.
- [macOS] Create separate document icons when visual distinction among supported file types helps recognition.
- [macOS] Build a custom document icon from any needed combination of background fill, center image, and succinct text, and let macOS compose and mask those elements into the folded-corner shape.
- [macOS] Make document-icon imagery simple, recognizable at every supplied size, and limited to a reduced palette of distinct colors.
- [macOS] Use one expressive background image without a center image when it communicates the document type clearly.
- [macOS] Reduce detail, line count, and line thickness appropriately at smaller document-icon sizes.
- [macOS] Keep important background content out of the top-right corner because the system masks it and overlays the white fold.
- [macOS] Supply background fills at 512x512 px @1x/1024x1024 px @2x, 256x256 px @1x/512x512 px @2x, 128x128 px @1x/256x256 px @2x, 32x32 px @1x/64x64 px @2x, and 16x16 px @1x/32x32 px @2x.
- [macOS] Use a simple, unambiguous familiar object as the center image only when it communicates the document type or app relationship.
- [macOS] Make the center-image canvas half the overall document-icon canvas size.
- [macOS] Supply center images at 256x256 px @1x/512x512 px @2x, 128x128 px @1x/256x256 px @2x, 32x32 px @1x/64x64 px @2x, and 16x16 px @1x/32x32 px @2x.
- [macOS] Define a center-image margin of about 10% of the canvas and keep about 80% of the image inside it, extending into the margin only for optical alignment.
- [macOS] Replace an unfamiliar document extension with a succinct descriptive term only when it improves understanding, and keep it legible at small sizes.

## [App icons](https://developer.apple.com/design/human-interface-guidelines/app-icons)

### Liquid Glass layer workflow
- [macOS] Build the app icon as a background layer plus one or more foreground layers so the system can create Liquid Glass dimensionality.
- [macOS] Import app-icon layers into Icon Composer, define the background, position foreground layers, configure system effects, annotate default/dark/mono variants, preview across system versions, and export for Xcode. Tool: `Icon Composer`.
- [macOS] Give foreground shapes clearly defined edges; do not use soft or feathered edges that weaken system highlights and shadows.
- [macOS] Vary foreground-layer opacity intentionally to increase depth, and preview transparency together with system effects in Icon Composer.
- [macOS] Make the background emphasize foreground content and verify every gradient under system lighting effects.
- [macOS] Prefer Icon Composer solid colors or gradients over imported background images.
- [macOS] Make any imported background layer full-bleed and opaque.
- [macOS] Prefer SVG or PDF vector foreground layers, outline artwork, and convert text to outlines.
- [macOS] Use lossless PNG for mesh gradients and raster artwork.
- [macOS] Supply square, unmasked layers and let the system apply the rounded-rectangle mask.
- [macOS] Never pre-mask layer corners; pre-masking harms specular highlights and produces jagged edges.
- [macOS] Center primary content so system masking and corner adjustments cannot truncate it; validate placement with Apple’s app-icon production grid.

### Design, effects, and appearances
- [all] Express one unique core concept with a minimal number of shapes and a simple solid or gradient background.
- [all] Keep the app-icon concept visually consistent across every supported platform and appearance.
- [macOS] Prefer filled, overlapping foreground shapes when transparency and blur can create meaningful depth.
- [all] Include text only when essential to the brand or experience; never depend on app-icon text for accessibility or localization.
- [all] Omit redundant app names, commands such as “Watch” or “Play,” and context labels such as “New” from the app icon.
- [all] Prefer illustration over photography and never use an app screenshot or replica of standard UI as the app icon.
- [all] Avoid extremely thin lines and sharp corners that lose crispness at small sizes.
- [all] Never reproduce Apple hardware in an app icon.
- [macOS] Let the system create specular highlights, interlayer shadows, beveled edges, blurs, glows, refraction, and translucency; do not bake these static effects into layers.
- [macOS] If a custom visual effect is essential, test it in Icon Composer, Device Hub, and on physical hardware for conflicts with system effects.
- [macOS] Group layers only when an effect must apply to them as one unit, then configure group-level Liquid Glass attributes in Icon Composer.
- [macOS] Keep the icon’s core features identical across default, dark, clear, and tinted appearances.
- [macOS] Make dark variants subdued and clear/tinted variants more subdued while preserving visibility, legibility, and recognition.
- [macOS] Derive the dark icon from the light icon with complementary colors, avoid excessively bright imagery, and prefer color backgrounds for contrast.
- [macOS] Supply a 1024x1024 px layered square layout for default, dark, clear light, clear dark, tinted light, and tinted dark appearances.
- [macOS] Use sRGB, Gray Gamma 2.2, or Display P3 color space as appropriate and include no unsupported color space.
- [macOS] Let the system scale the 1024x1024 px icon for Settings, notifications, and other smaller placements.

## [Images](https://developer.apple.com/design/human-interface-guidelines/images)

- [macOS] Provide @1x and @2x assets for every bitmap image and identify the scale in the asset filename.
- [all] Design raster assets at the lowest required resolution and scale them up for higher-resolution variants.
- [all] Align vector control points to whole values at 1x when raster-grid sharpness matters.
- [all] Save bitmap or raster artwork as de-interlaced PNG.
- [all] Use an 8-bit color palette for PNG artwork that does not require full 24-bit color.
- [all] Save photos as optimized JPEG or HEIC.
- [all] Save flat icons and scalable flat artwork as PDF or SVG.
- [all] Include a color profile in every image.
- [macOS] Test every image on a representative range of actual Mac displays and scale factors for pixelation, stretching, and compression.
- [macOS] Use SwiftUI image facilities or `NSImageView` for image presentation rather than an untested custom raster pipeline. APIs: SwiftUI `Image`; AppKit `NSImageView`.

## [Motion](https://developer.apple.com/design/human-interface-guidelines/motion)

- [all] Add motion only when it supports status, feedback, instruction, continuity, or another clear purpose.
- [all] Remove gratuitous or excessive animation that distracts, disconnects, or causes discomfort.
- [all] Make motion optional and never make it the sole carrier of important information.
- [all] Pair motion-based feedback with another modality such as audio, text, or an available haptic.
- [all] Make custom feedback motion follow the initiating gesture and preserve the expected direction when reversed or dismissed.
- [all] Keep feedback animation brief, precise, and tightly coupled to the action it acknowledges.
- [all] Avoid adding custom motion to frequently repeated UI interactions when standard components already provide feedback.
- [all] Let people cancel motion and continue interacting without waiting for an animation to finish.
- [all] Use animated SF Symbols instead of custom animation when an appropriate symbol effect communicates the state.
- [all] For games, maintain a consistent frame rate of 30 to 60 fps by default on supported hardware.
- [all] For games, provide visual-quality or power modes when they materially help people optimize performance or battery life.
- [macOS] Expect Liquid Glass motion to be more subdued for trackpad interaction than for direct touch; do not force touch-strength motion onto trackpad input.
- [macOS] Prefer system components whose motion automatically responds to accessibility settings and input method.

## [Branding](https://developer.apple.com/design/human-interface-guidelines/branding)

- [all] Use one defined brand voice and tone consistently across all displayed writing.
- [macOS] Choose an app accent color only with the expectation that the person’s macOS accent-color choice can replace it.
- [all] Use a brand font only if it remains legible at every size and supports bold text and larger type.
- [all] Prefer a brand font for headlines and subheadings and the system font for small body copy and captions when the brand font is less legible.
- [all] Make branding defer to content and controls; remove brand-only elements that consume useful content space.
- [all] Keep standard UI patterns, component locations, behaviors, and action symbols even in a highly stylized interface.
- [all] Display the logo inside the app only when it supplies essential context.
- [all] Never use a launch screen as a branding opportunity; place optional branding in a welcome or onboarding experience after launch.
- [all] Keep Apple trademarks out of the app name and images and comply with Apple’s trademark guidelines.

## [Inclusion](https://developer.apple.com/design/human-interface-guidelines/inclusion)

### Inclusive design and language
- [all] Review words, images, and interactions iteratively from perspectives spanning age, gender identity, race, ethnicity, sexuality, physical and cognitive attributes, disability, language, culture, religion, education, beliefs, and socioeconomic context.
- [all] Recheck design assumptions as knowledge and understanding evolve; do not treat “inoffensive” as sufficient evidence of inclusion.
- [all] Make copy clear, direct, respectful, and free of unintended educational or cultural gatekeeping.
- [all] Address people directly as “you” or “your” instead of distancing labels such as “the user” or “the player.”
- [all] Reserve “we” and “our” for the software or company only when the referent is unambiguous and not condescending.
- [all] Replace specialized or technical terms with plain language; when a specialized term is unavoidable, define it before use and make the definition easy to find.
- [all] Replace culture-specific colloquialisms with plain language and never use exclusionary phrases such as “peanut gallery” or “grandfathered in.”
- [all] Include humor only after checking that it remains understandable, respectful, nonrepetitive, and localizable across supported cultures.
- [all] Present a clear, straightforward interface that follows familiar macOS conventions.
- [all] Provide optional step-by-step onboarding for newcomers and let experienced people skip directly to content.

### Identity, representation, and accessibility
- [all] Remove unnecessary references to gender from copy, avatars, emoji, glyphs, and characters.
- [all] Give people customization controls instead of imposing a specific gender on personal representations.
- [all] Use nongendered SF Symbols such as `person.crop.circle`, `person.3.fill`, or `figure.wave` for a generic person.
- [all] Collect gender only for a real health, legal, or similarly necessary purpose.
- [all] When gender is required, offer inclusive choices such as “nonbinary,” “self-identify,” and “decline to state,” and optionally collect pronouns needed for respectful address.
- [all] Portray a range of racial backgrounds, body types, ages, physical capabilities, identities, and activities in people-focused copy and imagery.
- [all] Do not encode occupation, behavior, heroism, or villainy through racial or gender stereotypes.
- [all] Review depicted places, homes, activities, and objects for unnecessary assumptions about affluence or social context.
- [all] Never assume a narrow family structure or require security questions based on college, car ownership, color vision, or another nonuniversal experience.
- [all] Use broadly answerable prompts based on experiences people can reasonably share when identity questions are necessary.
- [all] Support VoiceOver, Display Accommodations, closed captioning, Switch Control, and Speak Screen where the platform exposes them.
- [all] Never assume a disability makes someone uninterested in any app feature or experience.
- [all] Include people with disabilities in representative imagery and never use disability as a metaphor for a negative quality.
- [all] Use people-first language by default, and follow the self-identification preference of a specific person or community when known.
- [all] Make content perceivable through sight, hearing, or touch and interactions familiar and consistent.

### Language and locale
- [all] Internationalize text and region-sensitive date, time, number, and currency formatting before localization. Tool/API reference: Xcode `Localization`.
- [all] Provide translated text and resources for every locale the app claims to support.
- [all] Prefer plain language, nongendered copy, diverse representation, and culture-neutral examples to reduce localization failure.
- [all] Prefer SF Symbols that supply language-specific and bidirectional variants when an appropriate symbol exists.
- [all] Verify that every communicative color has the intended cultural meaning in every supported locale.

## [Writing](https://developer.apple.com/design/human-interface-guidelines/writing)

- [all] Define the app’s voice from its audience, desired emotional effect, and familiar vocabulary, then maintain a shared list of approved terms.
- [all] Keep the voice consistent but vary tone according to the person’s physical context, task, success, or failure.
- [all] Use the fewest easily understood words that convey the exact intended meaning and read final copy aloud.
- [all] Use simple, plain, accessible, localizable language without jargon or gendered terminology.
- [all] Put the most important information first on every screen and split multiple ideas across screens when that improves flow.
- [all] Write in active voice and label buttons and links with clear verbs in nearly every case.
- [all] Replace clever labels such as “Let’s do it!” with direct actions such as “Send.”
- [all] Replace “Click here” links with descriptions of the destination or action.
- [all] Reuse defined language patterns for repeated states, controls, and flows.
- [all] Choose title case or sentence case for each UI-element category and apply the choice consistently; honor component-specific capitalization rules.
- [all] Start multistep flows with clear language such as “Get Started,” use one consistent transition pattern such as “Continue” or “Next,” and mark completion with language such as “Done.”
- [all] Remove unnecessary possessive pronouns, use them consistently when required, and never switch perspective midflow.
- [all] Avoid “we” because the referent is ambiguous; replace messages such as “We’re having trouble loading this content” with direct status such as “Unable to load content.”
- [macOS] Describe pointer interactions as “click,” not “tap,” unless the app is specifically describing another input device.
- [all] Give every empty state a useful, context-appropriate next step and, where possible, a button or link that performs it.
- [all] Never put crucial information only in an empty state because the state is temporary.
- [all] Prevent errors where possible; otherwise place the message beside the problem, avoid blame, explain the fix, and use a concrete constraint such as “at least 8 characters.”
- [all] Remove insincere error interjections such as “oops!” and “uh-oh.”
- [all] Redesign an interaction when wording alone cannot resolve a common error.
- [all] Match a message’s delivery mechanism and tone to its urgency, importance, context, required action, and supporting detail.
- [all] Label settings plainly; if explanation is needed, describe the enabled behavior and omit redundant description of the disabled inverse.
- [all] Link directly to a setting or provide a button instead of describing where to find it.
- [all] Label every text field and provide a formatting hint or placeholder such as `name@example.com` when the expected format is not obvious.
- [all] Put text-entry errors beside the field and state how to correct the input rather than what the person did wrong.
- [all] Replace unhelpful messages such as “Invalid name” with a specific corrective instruction.

## [Right to left](https://developer.apple.com/design/human-interface-guidelines/right-to-left)

### Layout, text, numbers, and controls
- [all] Use system-provided UI and standard layouts so automatic RTL mirroring works by default. API/reference: SwiftUI `Preparing views for localization`.
- [all] When automatic mirroring is insufficient, align one- and two-line text to the current interface reading direction.
- [all] Align a paragraph of three or more lines to the paragraph’s language rather than the surrounding interface direction.
- [all] Give every item in one list the same alignment, including items written in another script.
- [all] Use locale-appropriate Western or Eastern Arabic numerals for number-centric content and otherwise rely on system number formatting.
- [all] Never reverse the digit order within one number, phone number, or credit-card number.
- [all] Reverse the order of numeric labels that communicate progress, counting direction, or sequence, but never flip the numeral glyphs.
- [all] Mirror sliders and progress indicators so forward progress follows reading direction, and swap their beginning/end glyphs or images with them.
- [all] Mirror back, next, and previous controls that navigate a fixed order.
- [all] Never mirror a control that names a literal direction or points to an actual onscreen area.
- [all] Increase Arabic or Hebrew type by about 2 points when necessary to balance it visually beside all-capital Latin text.

### Images and icons
- [all] Do not mirror photographs, illustrations, general artwork, copyrighted images, logos, universal signs, or checkmarks.
- [all] Create a separate direction-aware artwork variant when reading direction is essential to the image’s meaning.
- [all] Reverse positions of ordered images when chronology, alphabetization, preference, or another sequence gives the order meaning.
- [all] Prefer SF Symbols with automatic RTL and Arabic/Hebrew variants; declare directionality for custom symbols.
- [all] Mirror icons that depict text alignment or reading direction.
- [all] Localize icon text that represents a writing-system concept, or replace non-writing icon text with a text-free design.
- [all] Mirror icons that depict semantic forward or backward motion.
- [all] Preserve real-world object orientation unless the object itself indicates direction.
- [all] Evaluate each badge, slash, magnifier, and base layer separately before mirroring a complex icon.
- [all] Mirror a badge when it depicts mirrored UI; otherwise position it to preserve meaning and optical balance.
- [all] Preserve the orientation of a handed tool component while mirroring the base icon when that combination best preserves meaning.

## [Feedback](https://developer.apple.com/design/human-interface-guidelines/feedback)

- [all] Match feedback prominence and interruption to the significance of the status, result, warning, or correction.
- [all] Present routine status passively and interrupt only for information such as avoidable data loss that requires immediate attention.
- [all] Make every feedback state accessible through multiple applicable modalities such as color, text, sound, haptics, and VoiceOver.
- [all] Place status feedback beside the item it describes whenever possible so people keep context.
- [all] Use alerts only for critical and preferably actionable information.
- [all] Warn before unexpected, irreversible data loss, but do not warn when data loss is the clear expected result of the chosen action.
- [all] Confirm completion only for a sufficiently significant action; assume routine successful actions do not need extra confirmation.
- [all] When a command cannot run, say that it failed and explain why.

## [Loading](https://developer.apple.com/design/human-interface-guidelines/loading)

- [all] Show content or a placeholder immediately instead of leaving a blank view while loading.
- [all] Replace placeholder text, graphics, or animation incrementally as real content becomes available.
- [all] Load in the background and keep unrelated actions available while people wait.
- [all] For an unavoidable long load, show useful or interesting content and estimate remaining time accurately enough not to cut it off or repeat it excessively.
- [macOS] Download large assets after installation, during updates, or at another nondisruptive time instead of blocking install or launch. API: `BackgroundAssets` framework.
- [all] For any load longer than a moment or two, communicate both that loading is in progress and how long it may take.
- [all] Use a determinate progress indicator when duration or completion fraction is known and an indeterminate indicator only when it is unknown.
- [all] Prefer the system progress indicator in ordinary apps; use a custom loading view only when the product context, such as a game, makes the standard component inappropriate.

## [Launching](https://developer.apple.com/design/human-interface-guidelines/launching)

- [all] Make the first usable screen ready immediately and keep launch under the couple-of-seconds threshold people may tolerate.
- [macOS] Do not create an iOS-style launch screen; macOS does not require launch screens.
- [all] If a splash graphic is necessary, show it at the beginning of optional onboarding or after launch completes, never as a launch blocker.
- [macOS] Restore the previous state at restart, including the latest scroll position and every window’s previous state and location.
- [all] Restore granular state so people never have to retrace completed navigation after restart.

## Contradictions with pre-2025 practice

- [macOS] Replace the pre-2025 flattened macOS app-icon workflow with a layered background-plus-foreground design authored in Icon Composer; Apple updated the page on June 9, 2025 for layered Liquid Glass icons and refined it again on June 8, 2026.
- [macOS] Remove manually baked app-icon highlights, interlayer shadows, bevels, blur, glow, and pre-rounded masks; the Liquid Glass system now applies dynamic specular highlights, refraction, translucency, masking, and shadows to unmasked layers.
- [macOS] Design and verify default, dark, clear light, clear dark, tinted light, and tinted dark icon appearances; a stale workflow that supplies only one traditional macOS icon no longer covers the current appearance model.
- [macOS] Keep the same core app-icon features across all appearances instead of swapping artwork between light, dark, clear, and tinted variants.
- [macOS] Treat trackpad-driven Liquid Glass motion as intentionally subdued instead of reproducing the stronger direct-touch response; this input-dependent motion guidance was added September 9, 2025.
- [all] Add SF Symbols 7 Draw On/Draw Off and single-source gradient rendering to the symbol vocabulary; Apple added this guidance July 28, 2025.
- [all] Treat Magic Replace as the default replacement animation for related SF Symbols, with down-up fallback for unrelated symbols, instead of assuming down-up is always the default.
- [all] Use Apple’s June 9, 2025 standard-action SF Symbol mappings rather than relying on older ad hoc glyph choices.
- [all] Schedule large post-install and update assets with Background Assets at nondisruptive times instead of making launch or installation wait; Apple revised this guidance June 9, 2025.
- [all] Evaluate and publish Accessibility Nutrition Labels and explicitly test Assistive Access and Switch Control support; Apple added this guidance June 9, 2025 and split detailed Dynamic Type and VoiceOver guidance into their own pages in March 2025.
- [all] Use possessive pronouns sparingly, keep their perspective consistent, and avoid ambiguous “we” entirely; Apple added and clarified this writing guidance December 16, 2025.
- [macOS] Do not invent a launch screen for platform parity with iOS; the current page explicitly says macOS does not require one and branding guidance forbids treating launch as an advertising opportunity.

## Numbers

- [all] Allow text enlargement of “at least 200 percent.”
- [macOS] Use the macOS custom-type “Default size” of “13 pt” and “Minimum size” of “10 pt.”
- [all] Meet WCAG Level AA “4.5:1” minimum contrast for text “Up to 17 pts” at “All” weights.
- [all] Meet WCAG Level AA “3:1” minimum contrast for text at “18 pts” at “All” weights.
- [all] Meet WCAG Level AA “3:1” minimum contrast for “Bold” text at “All” sizes.
- [all] Keep Dark Mode contrast “no lower than 4.5:1” and strive for “7:1” for custom foreground/background colors, “especially in small text.”
- [macOS] Use the macOS “Default control size” of “28x28 pt” and “Minimum control size” of “20x20 pt.”
- [all] Add “about 12 points of padding” around elements that include a bezel.
- [all] Add “about 24 points of padding” around the visible edges of elements without a bezel.
- [all] Treat SF Symbols variable color as thresholds “between zero and 100 percent.”
- [all] Treat SF Symbols as having “nine symbol weights — from ultralight to black” and “three scales: small, medium (the default), and large.”
- [all] Use motion at a consistent “30 to 60 fps” for most games.
- [all] Treat RTL paragraphs as “three or more lines of text”; align “one- and two-line text blocks” to the current context.
- [all] Increase adjacent Arabic or Hebrew text by “about 2 points” when necessary to balance all-capital Latin text.
- [all] Show progress indicators when loading takes “more than a moment or two.”
- [all] Keep launch below “more than a couple of seconds” whenever possible.
- [macOS] Provide bitmap scale factors “@1x and @2x”; @1x is “1:1,” @2x is “2:1,” and @3x is “3:1” pixel density.
- [macOS] Supply the app-icon “Layout size” as “1024x1024 px,” with style “Layered” and appearances “Default, dark, clear light, clear dark, tinted light, tinted dark.”
- [macOS] Support app-icon color spaces “sRGB (color),” “Gray Gamma 2.2 (grayscale),” and “Display P3 (wide-gamut color).”
- [macOS] Assume a document icon can display “as small as 16x16 px.”
- [macOS] Supply document-icon background fills at “512x512 px @1x, 1024x1024 px @2x”; “256x256 px @1x, 512x512 px @2x”; “128x128 px @1x, 256x256 px @2x”; “32x32 px @1x, 64x64 px @2x”; and “16x16 px @1x, 32x32 px @2x.”
- [macOS] Make the document center image “half the size of the overall document icon canvas”; for a “32x32 px” document icon, use a “16x16 px” center-image canvas.
- [macOS] Supply document-icon center images at “256x256 px @1x, 512x512 px @2x”; “128x128 px @1x, 256x256 px @2x”; “32x32 px @1x, 64x64 px @2x”; and “16x16 px @1x, 32x32 px @2x.”
- [macOS] Define a document center-image margin of “about 10%” and keep the image in “about 80%” of its canvas; in a “256x256 px” canvas, fit most of the image in “205x205 px.”
