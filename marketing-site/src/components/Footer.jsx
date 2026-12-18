// Minimal footer — no invented press logos, testimonials, or stats.
// Excluded from the scroll-progress segment count (not a scroll "beat").

const CONTACTS = [
  { label: 'Pious Singh', email: 'pious.singh@latticecad.com' },
]

export default function Footer() {
  return (
    <footer className="border-t border-[var(--mid-warm)]/20 bg-[var(--base)] px-6 py-10 text-[var(--base-dark)]">
      <div className="mx-auto flex max-w-6xl flex-col items-center justify-between gap-4 sm:flex-row">
        {/* TODO (Part B item 1): swap for the real wordmark/logo SVG once a
            direction is chosen from the Canva collection. */}
        <p className="text-sm font-medium tracking-tight">Lattice</p>
        <p className="mono text-xs text-[var(--mid-warm)]">
          Precision hardware, generated and verified.
        </p>
        <p className="mono text-xs text-[var(--mid-warm)]">latticecad.com</p>
      </div>

      <div className="mx-auto mt-10 flex max-w-6xl flex-col items-center gap-3 border-t border-[var(--mid-warm)]/20 pt-8 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex flex-col items-center gap-1 sm:items-start">
          <p className="mono text-[11px] uppercase tracking-[0.2em] text-[var(--mid-warm)]">
            Contact
          </p>
          <div className="flex flex-col items-center gap-0.5 sm:items-start">
            {CONTACTS.map(({ label, email }) => (
              <a
                key={email}
                href={`mailto:${email}`}
                className="link-wipe mono text-xs text-[var(--base-dark)]"
              >
                {label} — {email}
              </a>
            ))}
          </div>
        </div>
        <p className="mono text-center text-[11px] text-[var(--mid-warm)] sm:text-right">
          &copy; {new Date().getFullYear()} Lattice CAD Rights, Inc. All rights reserved.
        </p>
      </div>
    </footer>
  )
}
