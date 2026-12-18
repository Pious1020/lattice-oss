const assert = require('node:assert/strict');
const test = require('node:test');
const { createSignupHandler, normalizeEmail, isValidEmail } = require('./handler');

test('normalizes and validates email addresses', () => {
  assert.equal(normalizeEmail('  Person@Example.COM '), 'person@example.com');
  assert.equal(isValidEmail('person@example.com'), true);
  assert.equal(isValidEmail('bad..person@example.com'), false);
});

test('requires durable storage before accepted success', async () => {
  const saved = [];
  const handler = createSignupHandler({
    requestId: () => 'req_test_1',
    rateLimiter: { allow: async () => true },
    storage: {
      findByEmail: async (email) => saved.some((row) => row.email === email),
      save: async (row) => { saved.push(row); return { durable: true }; },
    },
  });

  let response = await handler({ method: 'POST', body: 'email=Person%40Example.com' });
  assert.equal(response.status, 201);
  assert.deepEqual(response.body, { success: true, status: 'accepted', requestId: 'req_test_1' });
  assert.equal(saved[0].email, 'person@example.com');

  response = await handler({ method: 'POST', body: { email: 'person@example.com' } });
  assert.equal(response.body.status, 'duplicate');
  response = await handler({ method: 'POST', body: { email: 'bot@example.com', website: 'filled' } });
  assert.equal(response.status, 202);
  assert.equal(response.body.success, false);
  assert.equal(response.body.status, 'ignored');
  assert.equal(saved.length, 1);
  response = await handler({ method: 'POST', body: { email: 'bad' } });
  assert.equal(response.body.status, 'invalid_email');
  response = await handler({ method: 'GET', body: {} });
  assert.equal(response.status, 405);
  response = await handler({ method: 'POST', body: 'x'.repeat(4097) });
  assert.equal(response.status, 413);

  const limited = createSignupHandler({
    requestId: () => 'req_limit',
    rateLimiter: { allow: async () => false },
    storage: { findByEmail: async () => false, save: async () => ({ durable: true }) },
  });
  assert.equal((await limited({ method: 'POST', body: { email: 'a@example.com' } })).status, 429);

  const broken = createSignupHandler({
    requestId: () => 'req_broken',
    storage: { findByEmail: async () => false, save: async () => ({ durable: false }) },
  });
  response = await broken({ method: 'POST', body: { email: 'a@example.com' } });
  assert.equal(response.status, 503);
  assert.equal(response.body.success, false);
});
