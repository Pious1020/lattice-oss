'use strict';

const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { createSignupHandler, MAX_BODY_BYTES } = require('./handler');
const { createGoogleSheetsStore, SignupStoreError } = require('./google-sheets-store');

const SIGNUP_PATH = '/api/signup';
const STATIC_DIR = __dirname;
const DEFAULT_HOST = '127.0.0.1';
const DEFAULT_PORT = 4173;
const ENDPOINT_FILE = path.join(__dirname, '.signup-endpoint');

const CONTENT_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
};

/** Fixed-window limiter, bounded so a flood of distinct keys cannot grow it forever. */
function createRateLimiter({ limit = 5, windowMs = 60_000, maxKeys = 4096, now = Date.now } = {}) {
  const windows = new Map();
  return {
    async allow({ ip }) {
      const key = ip || 'unknown';
      const current = now();
      for (const [seen, entry] of windows) {
        if (entry.resetAt <= current) windows.delete(seen);
      }
      if (windows.size >= maxKeys && !windows.has(key)) return false;
      const entry = windows.get(key);
      if (!entry || entry.resetAt <= current) {
        windows.set(key, { count: 1, resetAt: current + windowMs });
        return true;
      }
      entry.count += 1;
      return entry.count <= limit;
    },
  };
}

// Over-limit bodies are drained rather than destroyed, so the client still
// reads the 413 instead of a socket error. Draining itself is bounded.
function readBody(request, maxBytes, drainLimit = maxBytes * 16) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    let exceeded = false;
    request.on('data', (chunk) => {
      size += chunk.length;
      if (size > maxBytes) {
        exceeded = true;
        chunks.length = 0;
        if (size > drainLimit) {
          request.destroy();
          reject(Object.assign(new Error('request too large'), { tooLarge: true }));
        }
        return;
      }
      chunks.push(chunk);
    });
    request.on('end', () => {
      if (exceeded) {
        reject(Object.assign(new Error('request too large'), { tooLarge: true }));
        return;
      }
      resolve(Buffer.concat(chunks).toString('utf8'));
    });
    request.on('error', reject);
  });
}

function sendJson(response, status, body) {
  const payload = JSON.stringify(body);
  response.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(payload),
    'cache-control': 'no-store',
    'x-content-type-options': 'nosniff',
  });
  response.end(payload);
}

/**
 * The tracked index.html ships `data-endpoint=""` so the static page claims no
 * storage. Only a server that holds a verified store rewrites it.
 */
function withEndpoint(html, configured) {
  if (!configured) return html;
  return html.replace('data-endpoint=""', `data-endpoint="${SIGNUP_PATH}"`);
}

function resolveStaticPath(urlPath) {
  const decoded = decodeURIComponent(urlPath.split('?')[0]);
  const relative = decoded === '/' ? 'index.html' : decoded.replace(/^\/+/, '');
  const resolved = path.resolve(STATIC_DIR, relative);
  const root = path.resolve(STATIC_DIR);
  if (resolved !== root && !resolved.startsWith(root + path.sep)) return null;
  if (!CONTENT_TYPES[path.extname(resolved)]) return null;
  return resolved;
}

function createSignupServer({ store = null, rateLimiter = createRateLimiter() } = {}) {
  const configured = Boolean(store);

  // Built per request so the sheet's duplicate outcome cannot leak between
  // concurrent submissions.
  function handlerForRequest(state) {
    return createSignupHandler({
      rateLimiter,
      requestId: () => `signup_${crypto.randomUUID()}`,
      storage: {
        findByEmail: (email) => store.findByEmail(email),
        save: async (row) => {
          const result = await store.save(row);
          state.duplicate = result && result.duplicate === true;
          return result;
        },
      },
    });
  }

  return http.createServer(async (request, response) => {
    const urlPath = (request.url || '/').split('?')[0];

    if (urlPath === SIGNUP_PATH) {
      if (!configured) {
        sendJson(response, 503, { success: false, status: 'storage_unavailable', requestId: 'unconfigured' });
        return;
      }
      let body;
      try {
        body = await readBody(request, MAX_BODY_BYTES);
      } catch (error) {
        if (error.tooLarge) {
          sendJson(response, 413, { success: false, status: 'request_too_large', requestId: 'oversized' });
        }
        return;
      }
      const state = { duplicate: false };
      const result = await handlerForRequest(state)({
        method: request.method,
        body,
        ip: request.socket.remoteAddress,
      });
      // Preserve the sheet's duplicate outcome, which the generic handler
      // cannot observe because the sheet dedupes during the write.
      if (result.status === 201 && state.duplicate) {
        sendJson(response, 200, { ...result.body, status: 'duplicate' });
        return;
      }
      sendJson(response, result.status, result.body);
      return;
    }

    if (request.method !== 'GET' && request.method !== 'HEAD') {
      sendJson(response, 405, { success: false, status: 'method_not_allowed', requestId: 'static' });
      return;
    }

    const filePath = resolveStaticPath(urlPath);
    if (!filePath || !fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
      response.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' });
      response.end('not found\n');
      return;
    }

    const type = CONTENT_TYPES[path.extname(filePath)];
    if (path.extname(filePath) === '.html') {
      const html = withEndpoint(fs.readFileSync(filePath, 'utf8'), configured);
      response.writeHead(200, {
        'content-type': type,
        'content-length': Buffer.byteLength(html),
        'cache-control': 'no-store',
        'x-content-type-options': 'nosniff',
      });
      response.end(request.method === 'HEAD' ? undefined : html);
      return;
    }

    const bytes = fs.readFileSync(filePath);
    response.writeHead(200, {
      'content-type': type,
      'content-length': bytes.length,
      'x-content-type-options': 'nosniff',
    });
    response.end(request.method === 'HEAD' ? undefined : bytes);
  });
}

/** Endpoint comes from the environment or an untracked local file — never from tracked source. */
function resolveConfiguredEndpoint(env = process.env) {
  const fromEnv = (env.LATTICE_SIGNUP_SHEETS_ENDPOINT || '').trim();
  if (fromEnv) return fromEnv;
  try {
    return fs.readFileSync(ENDPOINT_FILE, 'utf8').trim();
  } catch {
    return '';
  }
}

async function main() {
  const host = process.env.LATTICE_SIGNUP_HOST || DEFAULT_HOST;
  const port = Number(process.env.LATTICE_SIGNUP_PORT || DEFAULT_PORT);
  const endpoint = resolveConfiguredEndpoint();

  let store = null;
  if (!endpoint) {
    console.warn(
      'signup store unconfigured: set LATTICE_SIGNUP_SHEETS_ENDPOINT or write apps/signup/.signup-endpoint.',
    );
    console.warn('the page will serve with data-endpoint="" and make no signup request.');
  } else {
    try {
      const candidate = createGoogleSheetsStore({ endpoint });
      await candidate.verify();
      store = candidate;
      console.log(`signup store verified: ${candidate.endpoint}`);
    } catch (error) {
      if (!(error instanceof SignupStoreError)) throw error;
      console.error(`signup store rejected: ${error.message}`);
      console.error('serving unconfigured; no signup will be accepted.');
    }
  }

  createSignupServer({ store }).listen(port, host, () => {
    console.log(`signup page on http://${host}:${port}/ (store ${store ? 'configured' : 'unavailable'})`);
  });
}

if (require.main === module) {
  main().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}

module.exports = {
  createSignupServer,
  createRateLimiter,
  resolveConfiguredEndpoint,
  withEndpoint,
  resolveStaticPath,
  SIGNUP_PATH,
};
