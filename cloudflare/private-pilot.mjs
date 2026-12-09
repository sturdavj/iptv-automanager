const SLOT = 'ebs-pilot-v1';
const MAX_BODY = 65536;
const encoder = new TextEncoder();
const feeds = new Map([
  ['EBS.eu', ['EbS (Private Pilot)', 'https://streams.prd.commavservices.eu/live/ebs/index.m3u8']],
  ['EBSPlus.eu', ['EbS Plus (Private Pilot)', 'https://streams.prd.commavservices.eu/live/ebsplus/index.m3u8']],
]);
const seed = [
  '#EXTM3U',
  ...Array.from(feeds, ([id, [name, url]]) => [
    `#EXTINF:-1 tvg-id="${id}" group-title="News;Government",${name}`, url
  ]).flat(),
  '',
].join('\n');

const digest = (s) => crypto.subtle.digest('SHA-256', encoder.encode(s));
async function matches(actual, expected) {
  if (!actual || actual.length > 512) return false;
  const [a, b] = await Promise.all([digest(actual), digest(expected)]);
  // Workers provides a constant-time comparison for equal-length digests.
  if (crypto.subtle.timingSafeEqual) return crypto.subtle.timingSafeEqual(a, b);
  const left = new Uint8Array(a), right = new Uint8Array(b);
  let diff = 0;
  for (let i = 0; i < right.length; i++) diff |= left[i] ^ right[i];
  return diff === 0;
}

function response(status, body = null, type = null, extra = {}) {
  const headers = { 'Cache-Control': 'private, no-store', 'Vary': 'Authorization',
    'X-Content-Type-Options': 'nosniff', ...extra };
  if (type) headers['Content-Type'] = type;
  return new Response(body, { status, headers });
}

// This staging scope explicitly limits publication to the two authorized public EbS feeds.
// Keep the names and IDs Kodi already uses, regardless of organizer display-name changes.
function verifiedPlaylist(m3u) {
  if (typeof m3u !== 'string') return false;
  const lines = m3u.trimEnd().split(/\r?\n/);
  if (lines.length !== 5 || lines[0] !== '#EXTM3U') return false;
  const found = new Set();
  for (let i = 1; i < lines.length; i += 2) {
    if (!lines[i].startsWith('#EXTINF:')) return false;
    const id = /\btvg-id="([^"]+)"/.exec(lines[i])?.[1];
    if (found.has(id) || feeds.get(id)?.[1] !== lines[i + 1]) return false;
    found.add(id);
  }
  return found.size === feeds.size;
}

function validHistory(state) {
  return !!state && typeof state === 'object' && !Array.isArray(state) &&
    Object.keys(state).length <= 2 &&
    Object.entries(state).every(([key, value]) =>
      /^[0-9a-f]{64}$/.test(key) && value && typeof value === 'object' &&
      Object.keys(value).every((k) => ['consecutive_failures','seen_available','last_status','failure_policy'].includes(k)) &&
      Number.isSafeInteger(value.consecutive_failures) && value.consecutive_failures >= 0 &&
      typeof value.seen_available === 'boolean' &&
      ['available','temporary','broken','rejected'].includes(value.last_status) &&
      (value.failure_policy === undefined || value.failure_policy === 2));
}

async function smallJson(request) {
  if (!request.body) throw new RangeError('missing body');
  let size = 0;
  const chunks = [];
  const reader = request.body.getReader();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.length;
      if (size > MAX_BODY) {
        await reader.cancel();
        throw new RangeError('body too large');
      }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const data = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { data.set(chunk, offset); offset += chunk.length; }
  return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(data));
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.protocol !== 'https:' || url.search) return response(404);
    const auth = request.headers.get('Authorization') || '';
    if (url.pathname === '/playlist.m3u') {
      if (!['GET','HEAD'].includes(request.method)) return response(405, null, null, { Allow: 'GET, HEAD' });
      const secret = env.KODI_PASSWORD;
      const basic = auth.length <= 512 && /^Basic ([A-Za-z0-9+/]+={0,2})$/i.exec(auth);
      if (!/^[A-Za-z0-9]{24,200}$/.test(secret ?? '') ||
          !await matches(basic?.[1], btoa('kodi:' + secret))) {
        return response(401, null, null, { 'WWW-Authenticate': 'Basic realm="IPTV pilot", charset="UTF-8"' });
      }
      // Persisted snapshots are only used if this worker accepted both authorized feeds.
      // In the event of missing/unreadable storage, the known-working two-feed seed remains.
      let snapshot;
      try { snapshot = await env.PLAYLIST_STATE?.get(SLOT, 'json'); } catch { /* retain the seed */ }
      const playlist = verifiedPlaylist(snapshot?.playlist) ? snapshot.playlist : seed;
      const extra = snapshot?.updatedAt && verifiedPlaylist(snapshot.playlist)
        ? { 'X-Playlist-Updated-At': snapshot.updatedAt } : {};
      return response(200, request.method === 'HEAD' ? null : playlist, 'application/x-mpegURL; charset=UTF-8', extra);
    }
    if (url.pathname !== '/internal/refresh') return response(404);
    const token = env.PLAYLIST_WRITE_TOKEN;
    if (!/^[0-9a-f]{64}$/.test(token ?? '') || token === env.KODI_PASSWORD ||
        !await matches(auth, 'Bearer ' + token)) return response(401);
    if (!env.PLAYLIST_STATE) return response(503);

    try {
      if (request.method === 'GET') {
        const current = await env.PLAYLIST_STATE.get(SLOT, 'json');
        return response(200, JSON.stringify(current?.history ?? {}), 'application/json');
      }
      if (request.method !== 'PUT') return response(405, null, null, { Allow: 'GET, PUT' });
      if (request.headers.get('Content-Type') !== 'application/json') return response(415);
      let input;
      try { input = await smallJson(request); } catch (error) {
        return response(error instanceof RangeError ? 413 : 400);
      }
      if (!input || !validHistory(input.history) ||
          !['updated','failed'].includes(input.outcome) ||
          (input.outcome === 'updated' ? !verifiedPlaylist(input.playlist) : 'playlist' in input)) return response(422);

      // A single snapshot write keeps the playlist, evidence and history together.
      // A failed organizer run may advance history, but must not replace the last good list.
      const current = await env.PLAYLIST_STATE.get(SLOT, 'json');
      const snapshot = input.outcome === 'updated'
        ? { playlist: seed, history: input.history, updatedAt: new Date().toISOString() }
        : { playlist: current?.playlist ?? seed, history: input.history, updatedAt: current?.updatedAt ?? null };
      await env.PLAYLIST_STATE.put(SLOT, JSON.stringify(snapshot));
      return response(204);
    } catch { return response(503); }
  },
};
