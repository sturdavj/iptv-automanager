import assert from 'node:assert/strict';
import { test } from 'node:test';
import worker from '../cloudflare/private-pilot.mjs';
import { readFile } from 'node:fs/promises';

const m3u = await readFile(new URL('../channels/ebs.m3u', import.meta.url), 'utf8');
const password = 'LocalFixtureOnly1234567890';
const token = 'b'.repeat(64);
const kodi = 'Basic ' + btoa('kodi:' + password);
const writer = 'Bearer ' + token;
const feed = 'a'.repeat(64);
const result = (outcome, consecutive_failures, failure_policy) => ({
  outcome, history: {
    [feed]: { consecutive_failures, seen_available: true, last_status: 'temporary', failure_policy },
  },
  ...(outcome === 'updated' ? { playlist: m3u } : {}),
});
function setup() {
  let value;
  const kv = {
    get: async () => value == null ? null : JSON.parse(value),
    put: async (_key, json) => { value = json; },
  };
  const env = { KODI_PASSWORD: password, PLAYLIST_WRITE_TOKEN: token, PLAYLIST_STATE: kv };
  const call = (path, method = 'GET', authorization, body) =>
    worker.fetch(new Request('https://test.example' + path, {
      method, headers: { ...(authorization ? { Authorization: authorization } : {}),
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : typeof body === 'string' ? body : JSON.stringify(body),
    }), env);
  return { env, kv, call };
}
const playlist = '/playlist.m3u', refresh = '/internal/refresh';

test('separates credentials and avoids cacheable responses', async () => {
  const { env, call } = setup();
  for (const auth of [undefined, writer, 'Basic ' + btoa('kodi:wrong')]) {
    const r = await call(playlist, 'GET', auth);
    assert.equal(r.status, 401);
    assert.equal(await r.text(), '');
    assert.equal(r.headers.get('Cache-Control'), 'private, no-store');
  }
  assert.equal((await call(refresh, 'GET', kodi)).status, 401);
  assert.equal((await call(refresh, 'PUT', kodi, result('updated', 0))).status, 401);
  assert.equal((await call(playlist, 'PUT', writer, {})).status, 405);
  assert.equal((await call(playlist + '?password=anything', 'GET', kodi)).status, 404);
  const r = await call(playlist, 'GET', kodi);
  assert.equal(r.status, 200);
  assert.match(await r.text(), /EbS Plus \(Private Pilot\)/);
  assert.equal(await (await call(playlist, 'HEAD', kodi)).text(), '');
  assert.equal((await call(playlist, 'GET', kodi.replace('Basic', 'basic'))).status, 200);
  env.KODI_PASSWORD = token;
  assert.equal((await call(refresh, 'GET', writer)).status, 401);
  delete env.KODI_PASSWORD;
  assert.equal((await call(playlist, 'GET', kodi)).status, 401);
});

test('the Worker serves direct provider links and never handles media requests', async () => {
  const { call } = setup();
  const m3uResponse = await call(playlist, 'GET', kodi);
  const addresses = (await m3uResponse.text()).trim().split('\n').filter(line => line.startsWith('https:'));
  assert.deepEqual(addresses, m3u.trim().split('\n').filter(line => line.startsWith('https:')));
  for (const path of ['/live/ebs/index.m3u8', '/segment.ts', '/proxy', '/guide.xml']) {
    const denied = await call(path, 'GET', kodi);
    assert.equal(denied.status, 404);
    assert.equal(await denied.text(), '');
  }
});

test('successful refresh plus failure retains the last good playlist and timestamp', async () => {
  const { call, kv } = setup();
  assert.deepEqual(await (await call(refresh, 'GET', writer)).json(), {});
  assert.equal((await call(refresh, 'PUT', writer, result('updated', 0))).status, 204);
  const r = await call(playlist, 'GET', kodi);
  const before = await r.text();
  const timestamp = r.headers.get('X-Playlist-Updated-At');
  assert.ok(Number.isFinite(Date.parse(timestamp)));
  assert.equal((await call(refresh, 'PUT', writer, result('failed', 1, 2))).status, 204);
  const restored = await (await call(refresh, 'GET', writer)).json();
  assert.equal(restored[feed].consecutive_failures, 1);
  assert.equal(restored[feed].failure_policy, 2);
  const retained = await call(playlist, 'GET', kodi);
  assert.equal(await retained.text(), before);
  assert.equal(retained.headers.get('X-Playlist-Updated-At'), timestamp);
  kv.put = async () => { throw Error('write unavailable'); };
  assert.equal((await call(refresh, 'PUT', writer, result('updated', 0))).status, 503);
  assert.equal(await (await call(playlist, 'GET', kodi)).text(), before);
});

test('invalid, oversized and out-of-scope inputs cannot replace the pilot', async () => {
  const { call } = setup();
  for (const candidate of [null, { ...result('updated', 0), playlist: m3u.replace('https://streams.prd.commavservices.eu', 'https://unapproved.invalid') },
      { ...result('updated', 0), playlist: m3u.split('\n').slice(0, 3).join('\n') },
      { ...result('failed', 0), playlist: m3u }, { ...result('updated', 0), history: { source_url: 'forbidden' } }]) {
    assert.equal((await call(refresh, 'PUT', writer, candidate)).status, 422);
  }
  assert.equal((await call(refresh, 'PUT', writer, 'x'.repeat(65537))).status, 413);
  assert.deepEqual(await (await call(refresh, 'GET', writer)).json(), {});
});

test('publisher and Worker interoperate over TLS and preserve the previous snapshot', async (t) => {
  const { spawn, execFileSync } = await import('node:child_process');
  const { readFile, writeFile, mkdtemp, rm } = await import('node:fs/promises');
  const { createServer } = await import('node:https');
  const { tmpdir } = await import('node:os');
  const { join } = await import('node:path');
  const { fileURLToPath } = await import('node:url');
  const { Readable } = await import('node:stream');
  const home = await mkdtemp(join(tmpdir(), 'iptv-pilot-test-'));
  t.after(() => rm(home, { recursive: true, force: true }));
  const keyPath = join(home, 'key.pem'), certPath = join(home, 'cert.pem');
  execFileSync('openssl', ['req','-x509','-newkey','rsa:2048','-nodes','-days','1',
    '-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1',
    '-keyout',keyPath,'-out',certPath], { stdio: 'ignore' });
  const { env, call } = setup();
  const server = createServer({ key: await readFile(keyPath), cert: await readFile(certPath) }, async (req, res) => {
    try {
      const request = new Request('https://127.0.0.1' + req.url, {
        method: req.method, headers: req.headers,
        ...(req.method === 'PUT' ? { body: Readable.toWeb(req), duplex: 'half' } : {}),
      });
      const out = await worker.fetch(request, env);
      res.writeHead(out.status, Object.fromEntries(out.headers));
      res.end(Buffer.from(await out.arrayBuffer()));
    } catch { res.writeHead(500).end(); }
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const origin = 'https://127.0.0.1:' + server.address().port;
  const publisher = fileURLToPath(new URL('../scripts/private-refresh.py', import.meta.url));
  // Simulate only the organizer's success/failure signal; the publisher, TLS, auth
  // and worker body storage are real in this test and use no external network.
  await writeFile(join(home, 'iptv_manager.py'), `
import json, os, pathlib, sys
def path(flag): return pathlib.Path(sys.argv[sys.argv.index(flag)+1])
assert "PRIVATE_REFRESH_WRITE_TOKEN" not in os.environ
failed = pathlib.Path("inconclusive").exists()
partial = pathlib.Path("partial").exists()
path("--report").write_text(json.dumps({"outcome":"failed" if failed else "updated", "eligible_channels":0 if failed else 1 if partial else 2}))
state = path("--state")
history = json.loads(state.read_text())
if failed or partial: assert history
history["${'a'.repeat(64)}"] = {"seen_available":True,"consecutive_failures":1 if partial else 0,"last_status":"broken" if partial else "temporary" if failed else "available"}
state.write_text(json.dumps(history))
if not failed:
    complete = ${JSON.stringify(m3u)}
    path("--output").write_text("\\n".join(complete.splitlines()[:3]) + "\\n" if partial else complete)
raise SystemExit(int(failed))
`);
  async function run(writeToken) {
    return new Promise((resolve, reject) => {
      const proc = spawn('python', [publisher], {
        cwd: home, env: { ...process.env, SSL_CERT_FILE: certPath,
          PRIVATE_REFRESH_ORIGIN: origin, PRIVATE_REFRESH_WRITE_TOKEN: writeToken },
      });
      let output = '';
      proc.stdout.on('data', x => { output += x; });
      proc.stderr.on('data', x => { output += x; });
      proc.on('error', reject);
      proc.on('close', code => resolve({code, output}));
    });
  }
  const good = await run(token);
  assert.equal(good.code, 0, good.output);
  const first = await call(playlist, 'HEAD', kodi);
  const originalTimestamp = first.headers.get('X-Playlist-Updated-At');
  assert.ok(Number.isFinite(Date.parse(originalTimestamp)));
  await writeFile(join(home, 'partial'), '');
  const partial = await run(token);
  assert.equal(partial.code, 1);
  assert.match(partial.output, /retained the last good playlist/);
  const partialHistory = await (await call(refresh, 'GET', writer)).json();
  assert.equal(partialHistory[feed].last_status, 'broken');
  assert.equal(partialHistory[feed].consecutive_failures, 1);
  assert.equal((await call(playlist, 'HEAD', kodi)).headers.get('X-Playlist-Updated-At'), originalTimestamp);
  await rm(join(home, 'partial'));
  await writeFile(join(home, 'inconclusive'), '');
  const failed = await run(token);
  assert.equal(failed.code, 1);
  assert.match(failed.output, /retained the last good playlist/);
  const denied = await run('c'.repeat(64));
  assert.equal(denied.code, 1);
  assert.doesNotMatch(denied.output, /https:|[bc]{64}/);
  assert.equal((await call(playlist, 'HEAD', kodi)).headers.get('X-Playlist-Updated-At'), originalTimestamp);
});
