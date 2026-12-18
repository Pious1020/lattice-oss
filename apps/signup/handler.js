'use strict';

const MAX_EMAIL_LENGTH = 254;
const MAX_BODY_BYTES = 4096;
const EMAIL_PATTERN = /^[a-z0-9][a-z0-9._%+-]*@[a-z0-9.-]+\.[a-z]{2,}$/i;

function normalizeEmail(value) { return String(value || '').trim().toLowerCase(); }
function isValidEmail(email) {
  return email.length <= MAX_EMAIL_LENGTH && !email.includes('..') && EMAIL_PATTERN.test(email);
}
function json(status, body) {
  return { status, headers: { 'content-type': 'application/json; charset=utf-8' }, body };
}

function createSignupHandler({ storage, rateLimiter = { allow: async () => true }, requestId = () => `signup_${Date.now().toString(36)}` } = {}) {
  if (!storage || typeof storage.findByEmail !== 'function' || typeof storage.save !== 'function') {
    throw new TypeError('storage adapter must implement findByEmail and save');
  }
  return async function handle(request = {}) {
    const id = String(requestId()).slice(0, 128);
    if (request.method && request.method.toUpperCase() !== 'POST') return json(405, { success: false, status: 'method_not_allowed', requestId: id });
    const raw = typeof request.body === 'string' ? request.body : request.body || {};
    let encoded;
    try { encoded = typeof raw === 'string' ? raw : JSON.stringify(raw); } catch { return json(400, { success: false, status: 'invalid_request', requestId: id }); }
    if (Buffer.byteLength(encoded, 'utf8') > MAX_BODY_BYTES) return json(413, { success: false, status: 'request_too_large', requestId: id });
    let input = raw;
    if (typeof raw === 'string') {
      try { input = Object.fromEntries(new URLSearchParams(raw)); } catch { return json(400, { success: false, status: 'invalid_request', requestId: id }); }
    }
    if (input.website) return json(202, { success: false, status: 'ignored', requestId: id });
    const email = normalizeEmail(input.email);
    if (!isValidEmail(email)) return json(400, { success: false, status: 'invalid_email', requestId: id });
    try {
      if (!(await rateLimiter.allow({ ip: request.ip, email }))) return json(429, { success: false, status: 'rate_limited', requestId: id });
      if (await storage.findByEmail(email)) return json(200, { success: true, status: 'duplicate', requestId: id });
      const result = await storage.save({ email, source: 'lattice-signup', requestId: id });
      if (!result || result.durable !== true) return json(503, { success: false, status: 'storage_unavailable', requestId: id });
    } catch {
      return json(503, { success: false, status: 'storage_unavailable', requestId: id });
    }
    return json(201, { success: true, status: 'accepted', requestId: id });
  };
}

module.exports = { createSignupHandler, normalizeEmail, isValidEmail, MAX_BODY_BYTES };
