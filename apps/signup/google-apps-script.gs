const SHEET_NAME = 'Signups';
const HEADERS = ['Timestamp', 'Email', 'Source'];

function doGet() {
  return jsonResponse({ success: true, service: 'lattice-signup' });
}

function doPost(event) {
  const parameters = event && event.parameter ? event.parameter : {};
  const trapValue = String(parameters.website || '').trim();

  // Silently accept bot submissions without writing them to the sheet.
  if (trapValue) {
    return jsonResponse({ success: true });
  }

  const email = String(parameters.email || '').trim().toLowerCase();

  if (!isValidEmail(email)) {
    return jsonResponse({ success: false, error: 'invalid_email' });
  }

  const lock = LockService.getScriptLock();
  let hasLock = false;

  try {
    lock.waitLock(5000);
    hasLock = true;

    const spreadsheet = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = spreadsheet.getSheetByName(SHEET_NAME)
      || spreadsheet.insertSheet(SHEET_NAME);

    ensureHeaders(sheet);

    if (hasEmail(sheet, email)) {
      return jsonResponse({ success: true, duplicate: true });
    }

    sheet.appendRow([new Date(), email, 'lattice-signup']);
    SpreadsheetApp.flush();

    return jsonResponse({ success: true });
  } catch (error) {
    console.error('Could not record signup', error);
    return jsonResponse({ success: false, error: 'storage_error' });
  } finally {
    if (hasLock) {
      lock.releaseLock();
    }
  }
}

function ensureHeaders(sheet) {
  if (sheet.getLastRow() > 0) {
    return;
  }

  sheet.appendRow(HEADERS);
  sheet.setFrozenRows(1);
  sheet.getRange(1, 1, 1, HEADERS.length).setFontWeight('bold');
}

function hasEmail(sheet, email) {
  const lastRow = sheet.getLastRow();

  if (lastRow < 2) {
    return false;
  }

  return sheet
    .getRange(2, 2, lastRow - 1, 1)
    .getDisplayValues()
    .some((row) => String(row[0]).trim().toLowerCase() === email);
}

function isValidEmail(email) {
  if (email.length > 254 || email.includes('..')) {
    return false;
  }

  return /^[a-z0-9][a-z0-9._%+-]*@[a-z0-9.-]+\.[a-z]{2,}$/i.test(email);
}

function jsonResponse(payload) {
  return ContentService
    .createTextOutput(JSON.stringify(payload))
    .setMimeType(ContentService.MimeType.JSON);
}
