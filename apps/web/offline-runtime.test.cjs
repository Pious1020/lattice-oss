const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const root = __dirname;
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');

test('browser entrypoint uses only local runtime and fonts', () => {
    const html = read('index.html');
    const css = read('style.css');
    assert.match(html, /Content-Security-Policy/);
    assert.match(html, /script defer src="vendor\/three-r128\.min\.js"/);
    const runtimeUrls = [
        ...html.matchAll(/<script\b[^>]*\bsrc=["']([^"']+)["']/gi),
        ...html.matchAll(/<link\b[^>]*\brel=["']stylesheet["'][^>]*\bhref=["']([^"']+)["']/gi),
    ].map((match) => match[1]);
    assert.ok(runtimeUrls.length >= 3);
    for (const url of runtimeUrls) {
        assert.doesNotMatch(url, /^(?:https?:)?\/\//i, `remote runtime URL: ${url}`);
    }
    assert.doesNotMatch(html, /(?:https?:)?\/\/(?:fonts\.[^/]+|[^/]*(?:cdn|cloudflare|jsdelivr)[^/]*)/i);
    assert.doesNotMatch(css, /@import\s|url\(\s*["']?(?:https?:)?\/\//i);
});

test('web JavaScript cannot inject remote scripts or styles', () => {
    for (const file of ['app.js', 'hero.js']) {
        const source = read(file);
        assert.doesNotMatch(source, /https?:\/\//i, `${file} contains a remote URL`);
        assert.doesNotMatch(source, /createElement\(\s*['"](?:script|style|link)['"]\s*\)|(?:\.src|\.href)\s*=\s*['"]?https?:/i, `${file} injects runtime resources`);
    }
});

test('vendored runtime has pinned hash and license metadata', () => {
    const manifest = JSON.parse(read('vendor/manifest.json'));
    assert.equal(manifest.three.version, '0.128.0');
    assert.equal(manifest.three.license, 'MIT');
    for (const [file, digest] of Object.entries(manifest.three.files)) {
        const assetPath = path.join(root, 'vendor', file);
        assert.ok(fs.existsSync(assetPath), file);
        assert.match(digest, /^sha384-[0-9a-f]{96}$/);
        const actual = crypto.createHash('sha384').update(fs.readFileSync(assetPath)).digest('hex');
        assert.equal(digest, `sha384-${actual}`, `${file} hash mismatch`);
    }
    const license = read('vendor/THREE-R128-LICENSE.txt');
    assert.match(license, /SPDX-License-Identifier: MIT/);
    assert.match(license, /Permission is hereby granted, free of charge/);
});

test('scene caption distinguishes failed, unverified, and proven runs', () => {
    const context = {
        document: {
            documentElement: {classList: {add() {}, remove() {}}},
            addEventListener() {},
        },
    };
    vm.runInNewContext(
        `${read('app.js')}\nthis.__sceneOwnerCaption = sceneOwnerCaption;`,
        context,
    );
    const caption = context.__sceneOwnerCaption;
    assert.equal(
        caption('failed-run', {passed: false, tier: 'mockup'}),
        'Scene owned by run failed-run. Geometry displayed; validation failed.',
    );
    assert.equal(
        caption('mockup-run', {passed: true, tier: 'mockup'}),
        'Scene owned by run mockup-run. Geometry displayed; requirements were not verified.',
    );
    assert.equal(
        caption('proven-run', {passed: true, tier: 'proven'}),
        'Scene owned by run proven-run',
    );
});
