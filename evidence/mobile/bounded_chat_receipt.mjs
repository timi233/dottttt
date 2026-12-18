// Private evidence candidate. No fetch, UI, storage or authorization. The caller
// supplies the verified origin, the real controller command, and the Response
// it received for that command. The controller still decides shape/ID/TTL;
// the caller owns the original fetch's deadline/abort and the command's ref.
export async function readChatReceipt(origin, command, response) {
  let reader = null, ok = false;
  try {
    const url = new URL(origin);
    if (url.origin !== origin || url.protocol !== 'https:' || !url.port ||
        !/^[a-z0-9.-]+\.[a-z][a-z0-9-]*$/.test(url.hostname)) return null;
    const prefix = origin + '/api/mobile/enrolled/chat/';
    if (!command || !['bootstrap', 'send', 'reply'].some(k => command.url === prefix + k)) return null;
    const isRead = command.url === prefix + 'reply' && command.options.body !== '{}';
    if (isRead && !/^\{"operation_id":"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}"\}(?![\s\S])/.test(command.options.body)) return null;
    const cap = isRead ? 8192 : 512;
    if (response.status !== 200 || response.type !== 'basic' || response.redirected !== false ||
        response.url !== command.url || response.bodyUsed !== false ||
        response.headers.get('Content-Type') !== 'application/json' ||
        response.headers.get('Cache-Control') !== 'no-store' ||
        response.headers.get('Content-Encoding') !== null) return null;
    const length = response.headers.get('Content-Length');
    if (typeof length !== 'string' || !/^[1-9][0-9]{0,3}$/.test(length) ||
        String(Number(length)) !== length || Number(length) > cap) return null;
    const bytes = new Uint8Array(Number(length));
    let used = 0;
    reader = response.body.getReader();
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      if (!(value instanceof Uint8Array) || !value.length || value.length > bytes.length - used) return null;
      bytes.set(value, used);
      used += value.length;
    }
    if (used !== bytes.length) return null;
    const raw = new TextDecoder('utf-8', {fatal:true, ignoreBOM:true}).decode(bytes);
    const body = JSON.parse(raw);
    // This private wire emits one compact JSON object. Require an exact
    // round trip so repeated keys cannot silently be collapsed by JSON.parse.
    if (body === null || Array.isArray(body) || typeof body !== 'object' || JSON.stringify(body) !== raw) return null;
    ok = true;
    return {url:response.url, status:response.status, body};
  } catch {
    return null;
  } finally {
    if (reader !== null) {
      if (!ok) { try { Promise.resolve(reader.cancel()).catch(() => {}); } catch {} }
      try { reader.releaseLock(); } catch {}
    }
  }
}
