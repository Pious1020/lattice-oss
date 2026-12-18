# Lattice signup page

A standalone static signup page. It does not share files, styles, or behavior
with `apps/web`.

## Same-origin handler

The browser defaults to unavailable (`data-endpoint=""`). Configure it with a
same-origin handler path when a durable deployment exists. `handler.js` defines
the server contract: bounded input, normalized email validation, honeypot
handling, an injectable rate limiter, and
a storage adapter whose `save()` must return `{ durable: true }`. Responses must
include `success`, an `accepted` or `duplicate` status, and a request ID before
the client reports success. Storage failures are reported as failures.

## Google Sheets store

`server.js` is a loopback-default server that serves this directory and exposes
the same-origin handler at `/api/signup`. `google-sheets-store.js` is the
storage adapter: it persists each signup into the Google Sheet behind the
Apps Script deployment defined by `google-apps-script.gs`.

The client stays same-origin. The browser never contacts `script.google.com`;
only the local server does, which is why no CORS or opaque-response handling is
involved and why the confirmed-response contract still holds end to end.

The sheet is the deduplication authority. A single `doPost` both checks for an
existing row and appends when the address is new, so the adapter's
`findByEmail` always reports false and `save` reports whether the sheet treated
the write as a duplicate.

### Configure

The Apps Script `/exec` URL is a capability URL: anyone holding it can append
rows. It is never stored in tracked source. Supply it by environment variable:

```sh
export LATTICE_SIGNUP_SHEETS_ENDPOINT='https://script.google.com/macros/s/<deployment-id>/exec'
node apps/signup/server.js
```

or by writing it to `apps/signup/.signup-endpoint`, which is gitignored.

At startup the server calls `doGet` and requires the `lattice-signup` service
marker. If the endpoint is missing, malformed, or unverifiable, the server
starts anyway and serves the page with `data-endpoint=""`, so an unreachable
store degrades to an honest "not connected" page rather than a silent failure.
Only a server holding a verified store rewrites the attribute to `/api/signup`.

`LATTICE_SIGNUP_HOST` (default `127.0.0.1`) and `LATTICE_SIGNUP_PORT` (default
`4173`) override the bind address.

### Redeploying the Apps Script

`google-apps-script.gs` is the source for the deployment. Bind it to the
receiving spreadsheet, deploy it as a web app that anyone can call, and pass
the resulting `/exec` URL to the server as above. Redeploying mints a new URL.

## Static preview

For a local preview without a store, from this directory:

```sh
python3 -m http.server 4173
```

The static preview remains unconfigured and makes no signup request.
