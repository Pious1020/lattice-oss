'use strict';

const MAX_RESPONSE_BYTES = 16 * 1024;
const DEFAULT_TIMEOUT_MS = 8000;

// The deployed Apps Script in google-apps-script.gs answers doGet with this
// marker. Verifying it is what lets the server claim a configured store.
const SERVICE_MARKER = 'lattice-signup';

class SignupStoreError extends Error {}

function parseEndpoint(endpoint) {
  let url;
  try {
    url = new URL(String(endpoint || '').trim());
  } catch {
    throw new SignupStoreError('signup endpoint is not a valid URL');
  }
  if (url.protocol !== 'https:') {
    throw new SignupStoreError('signup endpoint must use https');
  }
  if (url.hostname !== 'script.google.com') {
    throw new SignupStoreError('signup endpoint must be a script.google.com deployment');
  }
  if (!/^\/macros\/s\/[^/]+\/exec$/.test(url.pathname)) {
    throw new SignupStoreError('signup endpoint must be an Apps Script /macros/s/<id>/exec URL');
  }
  return url.toString();
}

async function readBoundedJson(response) {
  const declared = Number(response.headers?.get?.('content-length'));
  if (Number.isFinite(declared) && declared > MAX_RESPONSE_BYTES) {
    throw new SignupStoreError('signup response too large');
  }
  const text = await response.text();
  if (Buffer.byteLength(text, 'utf8') > MAX_RESPONSE_BYTES) {
    throw new SignupStoreError('signup response too large');
  }
  try {
    return JSON.parse(text);
  } catch {
    throw new SignupStoreError('signup response was not JSON');
  }
}

/**
 * Storage adapter that persists signups into the Google Sheet behind the
 * Apps Script deployment in `google-apps-script.gs`.
 *
 * The sheet is the deduplication authority: a single POST both checks for an
 * existing row and appends when the address is new. There is no read-only
 * query, so `findByEmail` always reports false and `save` reports whether the
 * sheet treated the write as a duplicate.
 */
function createGoogleSheetsStore({
  endpoint,
  fetchImpl = globalThis.fetch,
  timeoutMs = DEFAULT_TIMEOUT_MS,
} = {}) {
  const target = parseEndpoint(endpoint);
  if (typeof fetchImpl !== 'function') {
    throw new SignupStoreError('a fetch implementation is required');
  }

  async function request(init) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetchImpl(target, {
        redirect: 'follow',
        signal: controller.signal,
        ...init,
      });
      if (!response.ok) {
        throw new SignupStoreError(`signup endpoint returned ${response.status}`);
      }
      return await readBoundedJson(response);
    } catch (error) {
      if (error instanceof SignupStoreError) throw error;
      if (error.name === 'AbortError') throw new SignupStoreError('signup endpoint timed out');
      throw new SignupStoreError(`signup endpoint unreachable: ${error.message}`);
    } finally {
      clearTimeout(timer);
    }
  }

  return {
    endpoint: target,

    /** Confirms the deployment is reachable and is the Lattice signup script. */
    async verify() {
      const payload = await request({ method: 'GET', headers: { Accept: 'application/json' } });
      if (!payload || payload.success !== true || payload.service !== SERVICE_MARKER) {
        throw new SignupStoreError('signup endpoint is not the lattice-signup service');
      }
      return true;
    },

    // The sheet dedupes inside doPost; there is no separate lookup.
    async findByEmail() {
      return false;
    },

    async save({ email, source = 'lattice-signup' }) {
      const payload = await request({
        method: 'POST',
        headers: {
          'Content-Type': 'application/x-www-form-urlencoded',
          Accept: 'application/json',
        },
        body: new URLSearchParams({ email, source, website: '' }),
      });
      if (!payload || payload.success !== true) {
        const reason = payload && payload.error ? payload.error : 'unknown_error';
        throw new SignupStoreError(`sheet rejected the signup: ${reason}`);
      }
      return { durable: true, duplicate: payload.duplicate === true };
    },
  };
}

module.exports = { createGoogleSheetsStore, SignupStoreError, MAX_RESPONSE_BYTES };
