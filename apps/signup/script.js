const form = document.querySelector('.signup-form');
const emailInput = document.querySelector('#email');
const formStatus = document.querySelector('#form-status');
const submitButton = form.querySelector('button[type="submit"]');
const buttonLabel = submitButton.querySelector('.button-label');
const trapInput = form.querySelector('input[name="website"]');
const defaultButtonLabel = buttonLabel.textContent;
const emailDomains = [
  'COMPANY.COM',
  'ICLOUD.COM',
  'GMAIL.COM',
  'YAHOO.COM',
  'HOTMAIL.COM',
];
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
let placeholderTimer;
let domainIndex = 0;
let characterIndex = 0;
let isDeleting = false;
let isSubmitting = false;
const REQUEST_TIMEOUT_MS = 8000;
const MAX_RESPONSE_BYTES = 16 * 1024;

function stopPlaceholderAnimation() {
  window.clearTimeout(placeholderTimer);
}

function drawPlaceholder() {
  if (
    reducedMotion.matches
    || document.hidden
    || document.activeElement === emailInput
    || emailInput.value
  ) {
    return;
  }

  const domain = emailDomains[domainIndex];

  if (isDeleting) {
    characterIndex -= 1;
  } else {
    characterIndex += 1;
  }

  emailInput.placeholder = `YOU@${domain.slice(0, characterIndex)}`;

  let delay = isDeleting ? 34 : 68;

  if (!isDeleting && characterIndex === domain.length) {
    isDeleting = true;
    delay = 1400;
  } else if (isDeleting && characterIndex === 0) {
    isDeleting = false;
    domainIndex = (domainIndex + 1) % emailDomains.length;
    delay = 240;
  }

  placeholderTimer = window.setTimeout(drawPlaceholder, delay);
}

function startPlaceholderAnimation() {
  stopPlaceholderAnimation();

  if (reducedMotion.matches) {
    emailInput.placeholder = 'YOU@EXAMPLE.COM';
    return;
  }

  if (document.hidden || document.activeElement === emailInput || emailInput.value) {
    return;
  }

  emailInput.placeholder = `YOU@${emailDomains[domainIndex].slice(0, characterIndex)}`;
  placeholderTimer = window.setTimeout(drawPlaceholder, 420);
}

function resetPlaceholderAnimation() {
  domainIndex = 0;
  characterIndex = 0;
  isDeleting = false;
  startPlaceholderAnimation();
}

function getEndpoint() {
  const endpoint = (form.dataset.endpoint || '').trim();

  if (!endpoint) {
    return '';
  }

  try {
    const url = new URL(endpoint, window.location.origin);
    return url.origin === window.location.origin ? url.toString() : '';
  } catch {
    return '';
  }
}

function setSubmitting(isSubmitting) {
  form.setAttribute('aria-busy', String(isSubmitting));
  submitButton.disabled = isSubmitting;
  buttonLabel.textContent = isSubmitting ? 'SAVING...' : defaultButtonLabel;
}

emailInput.addEventListener('input', () => {
  emailInput.removeAttribute('aria-invalid');
  formStatus.textContent = '';
});

emailInput.addEventListener('focus', () => {
  stopPlaceholderAnimation();
  emailInput.placeholder = '';
});

emailInput.addEventListener('blur', () => {
  if (!emailInput.value) {
    resetPlaceholderAnimation();
  }
});

document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    stopPlaceholderAnimation();
  } else {
    startPlaceholderAnimation();
  }
});

reducedMotion.addEventListener('change', resetPlaceholderAnimation);
startPlaceholderAnimation();

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (isSubmitting) return;

  const emailIsValid = emailInput.validity.valid;
  emailInput.setAttribute('aria-invalid', String(!emailIsValid));

  if (!emailIsValid) {
    formStatus.textContent = 'ENTER A VALID EMAIL.';
    emailInput.focus();
    return;
  }

  const endpoint = getEndpoint();

  if (!endpoint) {
    formStatus.textContent = 'SIGNUP STORAGE IS NOT CONNECTED.';
    formStatus.focus?.();
    return;
  }

  setSubmitting(true);
  isSubmitting = true;
  formStatus.textContent = 'SAVING REQUEST...';

  const body = new URLSearchParams({
    email: emailInput.value.trim(),
    source: 'lattice-signup',
    website: trapInput.value,
  });

  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(endpoint, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
        Accept: 'application/json',
      },
      body,
      signal: controller.signal,
    });
    if (!response.ok) {
      const error = new Error(`signup request failed (${response.status})`);
      error.status = response.status;
      throw error;
    }
    const result = await window.LatticeSignupContract.readConfirmedResponse(
      response,
      MAX_RESPONSE_BYTES,
    );

    form.reset();
    emailInput.removeAttribute('aria-invalid');
    formStatus.textContent = 'REQUEST RECEIVED.';
    resetPlaceholderAnimation();
  } catch (error) {
    if (error.status === 429) formStatus.textContent = 'TOO MANY REQUESTS — TRY AGAIN LATER.';
    else if (error.name === 'AbortError') formStatus.textContent = 'REQUEST TIMED OUT — TRY AGAIN.';
    else formStatus.textContent = 'COULD NOT SAVE — TRY AGAIN.';
    formStatus.focus?.();
  } finally {
    window.clearTimeout(timeout);
    isSubmitting = false;
    setSubmitting(false);
  }
});
