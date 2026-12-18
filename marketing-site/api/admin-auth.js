// Login gate for /admin — the internal build-download area.
//
// This is a Vercel serverless function, so the check runs SERVER-SIDE: neither
// the credential nor the release URL is ever part of the client bundle. The
// browser posts a username/password and receives the download URL only on a
// successful check; a failed check returns a generic error and nothing else.
//
// Configuration (Vercel project → Settings → Environment Variables). The
// credentials have no default: until both are set, every login fails closed.
//
//   LATTICE_ADMIN_USER             username                (required)
//   LATTICE_ADMIN_PASSWORD_SHA256  hex SHA-256 of password (required)
//   LATTICE_MACOS_DOWNLOAD_URL     release artifact URL    (default: unset)
//   LATTICE_MACOS_BUILD_LABEL      version shown on card   (default: unset)
//
// docs/security.md sets the repo convention this follows: configuration comes
// from the process environment, and an unset or malformed value fails closed
// rather than degrading into an open door.

import { createHash, timingSafeEqual } from 'node:crypto'

const DEFAULT_USER = ''

// No password ships in the repository. Set LATTICE_ADMIN_PASSWORD_SHA256 to the
// hex SHA-256 of the password:
//   printf '%s' 'NEW_PASSWORD' | shasum -a 256
// An empty value is not a 32-byte digest, so digestsMatch() fails closed.
const DEFAULT_PASSWORD_SHA256 = ''

// ===========================================================================
// THE macOS ARTIFACT URL GOES HERE.
//
// Preferred: set LATTICE_MACOS_DOWNLOAD_URL in the Vercel project environment,
// so publishing a build needs no code change and no redeploy of this file.
// Fallback: replace the empty string below.
//
// Until one of the two is set, the gated page renders an honest "not published
// yet" state rather than a dead link. Do NOT point this at a build that has not
// been signed and notarized — that workstream owns when this becomes non-empty.
// ===========================================================================
const DEFAULT_MACOS_DOWNLOAD_URL = ''

const sha256Hex = (value) => createHash('sha256').update(value, 'utf8').digest('hex')

// Constant-time compare over fixed-width digests, so neither field leaks its
// prefix through response timing. A malformed configured digest yields a
// short buffer and returns false — fail closed.
function digestsMatch(aHex, bHex) {
  const a = Buffer.from(String(aHex), 'hex')
  const b = Buffer.from(String(bHex), 'hex')
  if (a.length !== 32 || b.length !== 32) return false
  return timingSafeEqual(a, b)
}

// Best-effort attempt throttle. Vercel may run several instances concurrently,
// so this bounds a single instance rather than the deployment: it slows a naive
// credential-stuffing loop, it does not stop a distributed one. Durable
// limiting belongs at the edge (Vercel Firewall rate-limit rule).
const WINDOW_MS = 60_000
const MAX_ATTEMPTS = 8
const attempts = new Map()

function throttled(ip) {
  const now = Date.now()
  for (const [key, rec] of attempts) {
    if (now - rec.start > WINDOW_MS) attempts.delete(key)
  }
  const rec = attempts.get(ip)
  if (!rec) {
    attempts.set(ip, { start: now, count: 1 })
    return false
  }
  rec.count += 1
  return rec.count > MAX_ATTEMPTS
}

function parseBody(req) {
  if (req.body && typeof req.body === 'object') return req.body
  if (typeof req.body === 'string') {
    try {
      return JSON.parse(req.body)
    } catch {
      return {}
    }
  }
  return {}
}

export default function handler(req, res) {
  // Credentials and release location are never cacheable.
  res.setHeader('Cache-Control', 'no-store')

  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ error: 'method_not_allowed' })
  }

  const ip = String(req.headers['x-forwarded-for'] || '').split(',')[0].trim() || 'unknown'
  if (throttled(ip)) {
    return res.status(429).json({ error: 'too_many_attempts' })
  }

  const body = parseBody(req)
  const username = typeof body.username === 'string' ? body.username : ''
  const password = typeof body.password === 'string' ? body.password : ''

  // Bounded input — never hash an unbounded request field.
  if (username.length > 256 || password.length > 512) {
    return res.status(400).json({ error: 'invalid_request' })
  }

  const expectedUser = process.env.LATTICE_ADMIN_USER || DEFAULT_USER
  const expectedPassword = (
    process.env.LATTICE_ADMIN_PASSWORD_SHA256 || DEFAULT_PASSWORD_SHA256
  )
    .trim()
    .toLowerCase()

  // Both fields are compared every time, and one generic failure covers both:
  // no early return, no account enumeration.
  const userOk = digestsMatch(sha256Hex(username), sha256Hex(expectedUser))
  const passOk = digestsMatch(sha256Hex(password), expectedPassword)

  if (!(userOk && passOk)) {
    return res.status(401).json({ error: 'invalid_credentials' })
  }

  const downloadUrl = String(
    process.env.LATTICE_MACOS_DOWNLOAD_URL || DEFAULT_MACOS_DOWNLOAD_URL
  ).trim()

  return res.status(200).json({
    ok: true,
    // Empty until a signed and notarized build is published. The client renders
    // an explicit pending state for the empty case rather than a dead link.
    downloadUrl,
    build: String(process.env.LATTICE_MACOS_BUILD_LABEL || '').trim(),
  })
}
