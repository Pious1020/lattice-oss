# Apple HIG design reference

This directory is Lattice's working reference for Apple's Human Interface
Guidelines (HIG), captured on 2026-07-15. It is an original, source-linked
summary, not a copy of Apple's text and not a substitute for the live HIG.

## Why this is not a crawler output

Apple's website terms reserve its site content and prohibit automated
page-scraping, robots, spiders, and mirroring. A Playwright program that copies
every rendered article into local Markdown would conflict with those terms and
would create a large copyrighted mirror. Lattice therefore keeps:

- a complete navigation inventory with canonical Apple URLs;
- a detailed paraphrase of the guidance that governs this macOS product;
- a dated audit that connects the guidance to the current native app;
- no Apple illustrations, videos, page HTML, or verbatim article archive.

See [Apple's Website Terms of Use](https://www.apple.com/legal/internet-services/terms/site.html).

## Files

- [SOURCE_MAP.md](SOURCE_MAP.md) inventories the HIG's top-level areas, leaf
  topics, component groups, and recent additions.
- [MACOS_DESIGN_REFERENCE.md](MACOS_DESIGN_REFERENCE.md) is the implementation
  reference for Lattice's AppKit and Metal interface.
- [LATTICE_AUDIT_2026-07-15.md](LATTICE_AUDIT_2026-07-15.md) evaluates the
  current native app and defines the correction order.

## How to maintain this reference

1. Start at the live [Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines/).
2. Review [What's new in design](https://developer.apple.com/design/whats-new/)
   for additions and changed guidance.
3. Compare the six category indexes and update `SOURCE_MAP.md` when Apple adds,
   moves, or removes a topic.
4. Read the live pages before making a consequential design decision. Update
   the paraphrase and its review date; don't paste the article into the repo.
5. Re-run the Lattice audit in Light, Dark, Increase Contrast, Reduce
   Transparency, Reduce Motion, and Full Keyboard Access configurations.

The live Apple pages remain authoritative. Search-engine indexes and cached
navigation counts can lag Apple's JavaScript-rendered documentation, so recent
pages are recorded explicitly in the source map.
