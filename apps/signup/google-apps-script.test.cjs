const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const rows = [];
const sheet = {
  appendRow(row) {
    rows.push([...row]);
  },
  getDisplayValues() {
    return rows.map((row) => row.map(String));
  },
  getLastRow() {
    return rows.length;
  },
  getRange(startRow, startColumn, rowCount) {
    return {
      getDisplayValues() {
        return rows
          .slice(startRow - 1, startRow - 1 + rowCount)
          .map((row) => [String(row[startColumn - 1])]);
      },
      setFontWeight() {},
    };
  },
  setFrozenRows() {},
};

const textOutput = (content) => ({
  content,
  setMimeType() {
    return this;
  },
});

const context = vm.createContext({
  console,
  ContentService: {
    MimeType: { JSON: 'application/json' },
    createTextOutput: textOutput,
  },
  LockService: {
    getScriptLock() {
      return {
        releaseLock() {},
        waitLock() {},
      };
    },
  },
  SpreadsheetApp: {
    flush() {},
    getActiveSpreadsheet() {
      return {
        getSheetByName() {
          return sheet;
        },
        insertSheet() {
          return sheet;
        },
      };
    },
  },
});

const scriptPath = path.join(__dirname, 'google-apps-script.gs');
vm.runInContext(fs.readFileSync(scriptPath, 'utf8'), context);

const parse = (output) => JSON.parse(output.content);

assert.deepEqual(parse(context.doGet()), {
  success: true,
  service: 'lattice-signup',
});

assert.equal(
  parse(context.doPost({ parameter: { email: 'not-an-email' } })).success,
  false,
);
assert.equal(rows.length, 0);

assert.equal(
  parse(context.doPost({
    parameter: { email: 'bot@example.com', website: 'spam.example' },
  })).success,
  true,
);
assert.equal(rows.length, 0);

assert.equal(
  parse(context.doPost({ parameter: { email: 'Person@Example.com' } })).success,
  true,
);
assert.equal(rows.length, 2);
assert.deepEqual(rows[0], ['Timestamp', 'Email', 'Source']);
assert.equal(rows[1][1], 'person@example.com');
assert.equal(rows[1][2], 'lattice-signup');

assert.equal(
  parse(context.doPost({ parameter: { email: 'person@example.com' } })).duplicate,
  true,
);
assert.equal(rows.length, 2);

console.log('Google Apps Script signup tests passed.');
