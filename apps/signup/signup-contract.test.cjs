const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { confirmedResult, readConfirmedResponse } = require('./signup-contract');

const response = (body, contentLength = null) => ({
  headers: { get: () => contentLength },
  text: async () => body,
});

test('only explicit accepted or duplicate confirmations count as success', () => {
  assert.equal(confirmedResult({ success: true, status: 'accepted', requestId: 'req_1' }), true);
  assert.equal(confirmedResult({ success: true, status: 'duplicate', requestId: 'req_2' }), true);
  for (const opaque of [
    undefined,
    {},
    { success: true },
    { success: true, status: 'accepted' },
    { success: true, status: 'queued', requestId: 'req_3' },
    { success: false, status: 'accepted', requestId: 'req_4' },
  ]) assert.equal(confirmedResult(opaque), false);
});

test('response reader rejects malformed, opaque, and oversized responses', async () => {
  await assert.rejects(readConfirmedResponse(response('not-json'), 1024), /invalid/);
  await assert.rejects(readConfirmedResponse(response('{"success":true}'), 1024), /unconfirmed/);
  await assert.rejects(readConfirmedResponse(response('{}', '2048'), 1024), /too large/);
  await assert.rejects(readConfirmedResponse(response('x'.repeat(1025)), 1024), /too large/);
  assert.equal(
    (await readConfirmedResponse(response('{"success":true,"status":"accepted","requestId":"req_5"}'), 1024)).requestId,
    'req_5',
  );
});

test('response reader cancels a chunked body as soon as its byte bound is exceeded', async () => {
  const chunks = [new Uint8Array(600), new Uint8Array(600)];
  let cancelled = false;
  const streamed = {
    headers: { get: () => null },
    body: {
      getReader: () => ({
        read: async () => (
          chunks.length ? { done: false, value: chunks.shift() } : { done: true }
        ),
        cancel: async () => { cancelled = true; },
      }),
    },
  };
  await assert.rejects(readConfirmedResponse(streamed, 1024), /too large/);
  assert.equal(cancelled, true);
});

test('page defaults unavailable and active client stays same-origin and readable', () => {
  const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
  const source = fs.readFileSync(path.join(__dirname, 'script.js'), 'utf8');
  assert.match(html, /data-endpoint=""/);
  assert.doesNotMatch(html, /script\.google\.com|https?:\/\//i);
  assert.doesNotMatch(source, /no-cors|mode\s*:/);
  assert.match(source, /url\.origin === window\.location\.origin/);
  assert.match(source, /readConfirmedResponse/);
  assert.match(source, /AbortController/);
  assert.match(source, /error\.status === 429/);
});
