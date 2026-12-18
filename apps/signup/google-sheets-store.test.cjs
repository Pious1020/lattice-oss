const assert = require('node:assert/strict');
const test = require('node:test');
const { createGoogleSheetsStore, SignupStoreError } = require('./google-sheets-store');

const ENDPOINT = 'https://script.google.com/macros/s/AKfyc_test_deployment_id/exec';

const respond = (body, { ok = true, status = 200, contentLength = null } = {}) => ({
  ok,
  status,
  headers: { get: () => contentLength },
  text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
});

test('rejects endpoints that are not Apps Script exec deployments', () => {
  for (const bad of [
    '',
    'not a url',
    'http://script.google.com/macros/s/abc/exec',
    'https://evil.example.com/macros/s/abc/exec',
    'https://script.google.com/macros/s/abc/dev',
    'https://script.google.com/some/other/path',
  ]) {
    assert.throws(() => createGoogleSheetsStore({ endpoint: bad, fetchImpl: async () => {} }), SignupStoreError, bad);
  }
  assert.doesNotThrow(() => createGoogleSheetsStore({ endpoint: ENDPOINT, fetchImpl: async () => {} }));
});

test('verify only accepts the lattice-signup service marker', async () => {
  const store = (payload) => createGoogleSheetsStore({
    endpoint: ENDPOINT,
    fetchImpl: async () => respond(payload),
  });
  assert.equal(await store({ success: true, service: 'lattice-signup' }).verify(), true);
  for (const wrong of [{ success: true }, { success: true, service: 'other' }, { success: false }]) {
    await assert.rejects(store(wrong).verify(), /not the lattice-signup service/);
  }
});

test('save reports durable writes and distinguishes duplicates', async () => {
  const sent = [];
  const store = createGoogleSheetsStore({
    endpoint: ENDPOINT,
    fetchImpl: async (url, init) => {
      sent.push({ url, method: init.method, body: init.body.toString() });
      return respond(sent.length === 1 ? { success: true } : { success: true, duplicate: true });
    },
  });

  assert.deepEqual(await store.save({ email: 'person@example.com' }), { durable: true, duplicate: false });
  assert.deepEqual(await store.save({ email: 'person@example.com' }), { durable: true, duplicate: true });

  assert.equal(sent[0].url, ENDPOINT);
  assert.equal(sent[0].method, 'POST');
  // The honeypot field must be sent empty so the script does not silently discard real signups.
  assert.match(sent[0].body, /email=person%40example\.com/);
  assert.match(sent[0].body, /source=lattice-signup/);
  assert.match(sent[0].body, /website=$/);
});

test('the sheet is the dedupe authority, so findByEmail never claims a hit', async () => {
  const store = createGoogleSheetsStore({ endpoint: ENDPOINT, fetchImpl: async () => respond({}) });
  assert.equal(await store.findByEmail('person@example.com'), false);
});

test('storage failures surface as errors rather than silent success', async () => {
  const failing = (impl) => createGoogleSheetsStore({ endpoint: ENDPOINT, fetchImpl: impl });

  await assert.rejects(
    failing(async () => respond({ success: false, error: 'storage_error' })).save({ email: 'a@example.com' }),
    /sheet rejected the signup: storage_error/,
  );
  await assert.rejects(
    failing(async () => respond({ success: false, error: 'invalid_email' })).save({ email: 'a@example.com' }),
    /invalid_email/,
  );
  await assert.rejects(
    failing(async () => respond('', { ok: false, status: 500 })).save({ email: 'a@example.com' }),
    /returned 500/,
  );
  await assert.rejects(
    failing(async () => respond('<html>not json</html>')).save({ email: 'a@example.com' }),
    /not JSON/,
  );
  await assert.rejects(
    failing(async () => { throw new Error('econnrefused'); }).save({ email: 'a@example.com' }),
    /unreachable/,
  );
});

test('oversized responses are refused by declared and actual length', async () => {
  const declared = createGoogleSheetsStore({
    endpoint: ENDPOINT,
    fetchImpl: async () => respond({ success: true }, { contentLength: String(32 * 1024) }),
  });
  await assert.rejects(declared.save({ email: 'a@example.com' }), /too large/);

  const actual = createGoogleSheetsStore({
    endpoint: ENDPOINT,
    fetchImpl: async () => respond('x'.repeat(17 * 1024)),
  });
  await assert.rejects(actual.save({ email: 'a@example.com' }), /too large/);
});

test('a hung endpoint aborts instead of hanging the request', async () => {
  const store = createGoogleSheetsStore({
    endpoint: ENDPOINT,
    timeoutMs: 10,
    fetchImpl: (url, init) => new Promise((resolve, reject) => {
      init.signal.addEventListener('abort', () => {
        reject(Object.assign(new Error('aborted'), { name: 'AbortError' }));
      });
    }),
  });
  await assert.rejects(store.save({ email: 'a@example.com' }), /timed out/);
});
