import { useState } from 'react'

// The /admin login gate and, behind it, the internal build-download panel.
//
// No credential lives in this bundle. The form posts to /api/admin-auth, which
// checks the password server-side and returns the release URL only on success
// (see marketing-site/api/admin-auth.js). If that function is not deployed the
// page fails closed with an honest message rather than pretending to gate.
//
// Deliberately static: no GSAP, no Lenis, no scroll machinery. This is a
// one-viewport utility page, and it borrows the marketing site's dark-section
// treatment (--base-dark + .grain) and type tokens so it reads as the same
// product without re-running the landing page's animation stack.

const AUTH_ENDPOINT = '/api/admin-auth'

const FIELD_CLASS =
  'mono w-full rounded-md border border-[var(--base)]/20 bg-transparent px-4 py-2.5 ' +
  'text-sm text-[var(--base)] outline-none transition-colors duration-200 ' +
  'placeholder:text-[var(--mid-warm)] focus:border-[var(--accent)]'

const LABEL_CLASS =
  'mono mb-2 block text-[11px] uppercase tracking-[0.2em] text-[var(--mid-warm)]'

// One line per failure mode. `offline` is the honest case: the gate endpoint
// answered with something that is not our JSON, which on a static-only host
// means the serverless function was never deployed.
const MESSAGES = {
  error: 'Incorrect username or password.',
  'rate-limited': 'Too many attempts. Wait a minute and try again.',
  offline: 'The login service is not reachable on this deployment. Nothing was verified.',
}

function LoginForm({ onAuthed }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [status, setStatus] = useState('idle') // idle | checking | error | rate-limited | offline

  const busy = status === 'checking'

  const onSubmit = async (event) => {
    event.preventDefault()
    if (busy || !username || !password) return
    setStatus('checking')

    try {
      const res = await fetch(AUTH_ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ username, password }),
      })

      if (res.status === 429) return setStatus('rate-limited')
      if (res.status === 401) return setStatus('error')
      // 404/405/5xx, or a host that served index.html for /api/*.
      if (!res.ok) return setStatus('offline')

      const data = await res.json()
      if (!data?.ok) return setStatus('error')

      setPassword('')
      onAuthed({
        url: String(data.downloadUrl || '').trim(),
        build: String(data.build || '').trim(),
      })
    } catch {
      setStatus('offline')
    }
  }

  return (
    <form onSubmit={onSubmit} className="w-full max-w-sm" noValidate>
      <p className="mono mb-5 text-xs uppercase tracking-[0.25em] text-[var(--accent)]">
        Restricted
      </p>
      <h1 className="type-display mb-3 text-3xl text-[var(--base)] sm:text-4xl">
        Internal builds.
      </h1>
      <p className="type-body mb-6 text-sm text-[var(--mid-warm)]">
        Sign in to reach the macOS download.
      </p>

      {/* Shown before sign-in on purpose. The panel behind the gate already
          states honestly that an unpublished build has no link, but someone who
          came here expecting a download should learn that *before* spending a
          login on it rather than after. */}
      <div className="mb-10 rounded-md border border-[var(--accent)]/25 px-4 py-3">
        <p className="mono mb-1.5 text-[11px] uppercase tracking-[0.2em] text-[var(--accent)]">
          Updating
        </p>
        <p className="type-body text-xs leading-relaxed text-[var(--mid-warm)]">
          The desktop app is being actively rebuilt, so there may be no download
          here right now. Nothing is broken — the link turns on again once a new
          build is published.
        </p>
      </div>

      <div className="mb-5">
        <label htmlFor="admin-username" className={LABEL_CLASS}>
          Username
        </label>
        <input
          id="admin-username"
          name="username"
          type="text"
          autoComplete="username"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck="false"
          required
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          className={FIELD_CLASS}
        />
      </div>

      <div className="mb-8">
        <label htmlFor="admin-password" className={LABEL_CLASS}>
          Password
        </label>
        <input
          id="admin-password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          className={FIELD_CLASS}
        />
      </div>

      <button
        type="submit"
        disabled={busy}
        className="mono w-full rounded-md bg-[var(--accent)] px-5 py-2.5 text-sm font-medium
                   text-[var(--base)] transition-opacity duration-200
                   hover:opacity-90 disabled:opacity-50"
      >
        {busy ? 'Checking…' : 'Sign in'}
      </button>

      {/* Reserved line, so an error does not shift the button on appearance. */}
      <p
        role="status"
        aria-live="polite"
        className="mono mt-4 min-h-[1.25rem] text-xs text-[var(--accent)]"
      >
        {MESSAGES[status] || ''}
      </p>
    </form>
  )
}

function ReleasePanel({ release }) {
  const published = Boolean(release.url)

  return (
    <div className="w-full max-w-md">
      <p className="mono mb-5 text-xs uppercase tracking-[0.25em] text-[var(--accent)]">
        Download
      </p>
      <h1 className="type-display mb-3 text-3xl text-[var(--base)] sm:text-4xl">
        Lattice for macOS.
      </h1>
      <p className="type-body mb-10 text-sm text-[var(--mid-warm)]">
        Apple silicon and Intel, macOS 13 or later.
      </p>

      <div className="rounded-lg border border-[var(--base)]/15 p-6">
        <div className="mb-6 flex items-baseline justify-between gap-4">
          <p className="mono text-sm text-[var(--base)]">Desktop app</p>
          <p className="mono text-[11px] uppercase tracking-[0.2em] text-[var(--mid-warm)]">
            {published ? release.build || 'Current' : 'Not published'}
          </p>
        </div>

        {published ? (
          <a
            href={release.url}
            className="mono block rounded-md bg-[var(--accent)] px-5 py-2.5 text-center text-sm
                       font-medium text-[var(--base)] transition-opacity duration-200
                       hover:opacity-90"
          >
            Download for macOS
          </a>
        ) : (
          <>
            <p
              aria-disabled="true"
              className="mono block cursor-not-allowed rounded-md border border-[var(--base)]/15
                         px-5 py-2.5 text-center text-sm text-[var(--mid-warm)]"
            >
              Download for macOS
            </p>
            {/* Honest pending state — the same rule the marketing page follows
                for the waitlist: no fabricated link, no fake success. */}
            <p className="type-body mt-4 text-xs text-[var(--mid-warm)]">
              This build has not been published yet. The link turns on once a
              signed, notarized artifact URL is configured.
            </p>
          </>
        )}
      </div>
    </div>
  )
}

export default function AdminGate() {
  const [release, setRelease] = useState(null)

  return (
    <main className="grain relative flex min-h-screen items-center justify-center overflow-hidden bg-[var(--base-dark)] px-6 py-16">
      <a
        href="/"
        className="link-wipe absolute left-6 top-5 z-20 text-base font-medium tracking-tight text-[var(--mid-warm)] lg:left-10"
      >
        Lattice
      </a>

      <div className="relative z-10 flex w-full justify-center">
        {release ? <ReleasePanel release={release} /> : <LoginForm onAuthed={setRelease} />}
      </div>
    </main>
  )
}
