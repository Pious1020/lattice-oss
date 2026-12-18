(function exposeSignupContract(root, factory) {
  const contract = factory();
  if (typeof module === 'object' && module.exports) module.exports = contract;
  if (root) root.LatticeSignupContract = contract;
}(typeof window === 'undefined' ? globalThis : window, () => {
  function confirmedResult(payload) {
    return Boolean(
      payload
      && payload.success === true
      && (payload.status === 'accepted' || payload.status === 'duplicate')
      && typeof payload.requestId === 'string'
      && payload.requestId.length > 0
      && payload.requestId.length <= 128,
    );
  }

  async function readConfirmedResponse(response, maxBytes) {
    const contentLength = Number(response.headers?.get('content-length'));
    if (Number.isFinite(contentLength) && contentLength > maxBytes) {
      throw new Error('signup response too large');
    }
    let text;
    if (response.body && typeof response.body.getReader === 'function') {
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let bytes = 0;
      text = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!(value instanceof Uint8Array)) {
          await reader.cancel();
          throw new Error('invalid signup response');
        }
        bytes += value.byteLength;
        if (bytes > maxBytes) {
          await reader.cancel();
          throw new Error('signup response too large');
        }
        text += decoder.decode(value, { stream: true });
      }
      text += decoder.decode();
    } else {
      text = await response.text();
      if (new TextEncoder().encode(text).length > maxBytes) {
        throw new Error('signup response too large');
      }
    }
    let payload;
    try {
      payload = JSON.parse(text);
    } catch {
      throw new Error('invalid signup response');
    }
    if (!confirmedResult(payload)) {
      throw new Error('unconfirmed signup response');
    }
    return payload;
  }

  return { confirmedResult, readConfirmedResponse };
}));
