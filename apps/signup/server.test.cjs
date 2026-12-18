const assert = require('node:assert/strict');
const test = require('node:test');
const {
  createSignupServer,
  createRateLimiter,
  resolveConfiguredEndpoint,
  withEndpoint,
  resolveStaticPath,
  SIGNUP_PATH,
} = require('./server');

function listen(server) {
  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      resolve({
        base: `http://127.0.0.1:${port}`,
        close: () => new Promise((done) => server.close(done)),
      });
    });
  });
}

const post = (base, body) => fetch(`${base}${SIGNUP_PATH}`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
  body: new URLSearchParams(body),
});

function memoryStore() {
  const rows = [];
  return {
    rows,
    async findByEmail() { return false; },
    async save({ email }) {
      const duplicate = rows.includes(email);
      if (!duplicate) rows.push(email);
      return { durable: true, duplicate };
    },
  };
}

test('an unconfigured server serves the page claiming no storage', async () => {
  const { base, close } = await listen(createSignupServer({ store: null }));
  try {
    const html = await (await fetch(`${base}/`)).text();
    assert.match(html, /data-endpoint=""/);

    const response = await post(base, { email: 'person@example.com' });
    assert.equal(response.status, 503);
    assert.equal((await response.json()).status, 'storage_unavailable');
  } finally {
    await close();
  }
});

test('a configured server points the page at the same-origin handler', async () => {
  const { base, close } = await listen(createSignupServer({ store: memoryStore() }));
  try {
    const html = await (await fetch(`${base}/`)).text();
    assert.match(html, /data-endpoint="\/api\/signup"/);
    assert.doesNotMatch(html, /script\.google\.com/);
  } finally {
    await close();
  }
});

test('signups are accepted once and reported as duplicates afterwards', async () => {
  const store = memoryStore();
  const { base, close } = await listen(createSignupServer({ store }));
  try {
    let response = await post(base, { email: 'Person@Example.com', source: 'lattice-signup', website: '' });
    assert.equal(response.status, 201);
    let payload = await response.json();
    assert.equal(payload.success, true);
    assert.equal(payload.status, 'accepted');
    assert.match(payload.requestId, /^signup_/);
    assert.deepEqual(store.rows, ['person@example.com']);

    response = await post(base, { email: 'person@example.com', website: '' });
    assert.equal(response.status, 200);
    payload = await response.json();
    assert.equal(payload.success, true);
    assert.equal(payload.status, 'duplicate');
    assert.deepEqual(store.rows, ['person@example.com']);
  } finally {
    await close();
  }
});

test('honeypot, invalid email, and wrong method never reach storage', async () => {
  const store = memoryStore();
  const { base, close } = await listen(createSignupServer({ store }));
  try {
    let response = await post(base, { email: 'bot@example.com', website: 'spam.example' });
    assert.equal(response.status, 202);
    assert.equal((await response.json()).status, 'ignored');

    response = await post(base, { email: 'not-an-email', website: '' });
    assert.equal(response.status, 400);
    assert.equal((await response.json()).status, 'invalid_email');

    response = await fetch(`${base}${SIGNUP_PATH}`, { method: 'GET' });
    assert.equal(response.status, 405);

    assert.deepEqual(store.rows, []);
  } finally {
    await close();
  }
});

test('a storage failure is reported as failure, never as acceptance', async () => {
  const broken = { async findByEmail() { return false; }, async save() { throw new Error('sheet down'); } };
  const { base, close } = await listen(createSignupServer({ store: broken }));
  try {
    const response = await post(base, { email: 'person@example.com', website: '' });
    assert.equal(response.status, 503);
    const payload = await response.json();
    assert.equal(payload.success, false);
    assert.equal(payload.status, 'storage_unavailable');
  } finally {
    await close();
  }
});

test('rate limiting rejects a burst from one client', async () => {
  const { base, close } = await listen(createSignupServer({
    store: memoryStore(),
    rateLimiter: createRateLimiter({ limit: 2, windowMs: 60_000 }),
  }));
  try {
    const statuses = [];
    for (let i = 0; i < 4; i += 1) {
      statuses.push((await post(base, { email: `p${i}@example.com`, website: '' })).status);
    }
    assert.deepEqual(statuses.slice(0, 2), [201, 201]);
    assert.deepEqual(statuses.slice(2), [429, 429]);
  } finally {
    await close();
  }
});

test('the rate limiter reopens after its window and stays bounded', async () => {
  let now = 1000;
  const limiter = createRateLimiter({ limit: 1, windowMs: 100, maxKeys: 2, now: () => now });
  assert.equal(await limiter.allow({ ip: 'a' }), true);
  assert.equal(await limiter.allow({ ip: 'a' }), false);
  now += 101;
  assert.equal(await limiter.allow({ ip: 'a' }), true);

  now += 1;
  assert.equal(await limiter.allow({ ip: 'b' }), true);
  assert.equal(await limiter.allow({ ip: 'c' }), false, 'exceeding maxKeys must fail closed');
});

test('oversized bodies are refused', async () => {
  const store = memoryStore();
  const { base, close } = await listen(createSignupServer({ store }));
  try {
    const response = await fetch(`${base}${SIGNUP_PATH}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: `email=${'x'.repeat(8192)}@example.com`,
    });
    assert.equal(response.status, 413);
    assert.deepEqual(store.rows, []);
  } finally {
    await close();
  }
});

test('static serving refuses traversal and unknown types', () => {
  assert.equal(resolveStaticPath('/../../README.md'), null);
  assert.equal(resolveStaticPath('/%2e%2e/%2e%2e/README.md'), null);
  assert.equal(resolveStaticPath('/handler.js.map'), null);
  assert.match(resolveStaticPath('/'), /index\.html$/);
  assert.match(resolveStaticPath('/styles.css'), /styles\.css$/);
});

test('the endpoint is never read from tracked source', () => {
  assert.equal(
    resolveConfiguredEndpoint({ LATTICE_SIGNUP_SHEETS_ENDPOINT: 'https://script.google.com/macros/s/x/exec' }),
    'https://script.google.com/macros/s/x/exec',
  );
  assert.equal(withEndpoint('data-endpoint=""', false), 'data-endpoint=""');
  assert.equal(withEndpoint('data-endpoint=""', true), 'data-endpoint="/api/signup"');
});
