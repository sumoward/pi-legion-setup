import { describe, it, expect, beforeAll, afterAll } from 'vitest';
import { spawn, ChildProcess } from 'child_process';
import * as http from 'http';

// Real executing integration test: spawns scripts/whisper_proxy.py and a
// stub upstream, then makes real HTTP requests. No file-content checks.
const TOKEN = 'test-token-' + 'x'.repeat(32);
let upstream: http.Server;
let proxy: ChildProcess;
let proxyPort = 0;

function freePort(): Promise<number> {
  return new Promise((resolve) => {
    const s = http.createServer();
    s.listen(0, '127.0.0.1', () => {
      const p = (s.address() as any).port;
      s.close(() => resolve(p));
    });
  });
}

function request(path: string, token?: string): Promise<number> {
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: '127.0.0.1', port: proxyPort, path, method: 'GET',
        headers: token ? { Authorization: `Bearer ${token}` } : {} },
      (res) => { res.resume(); res.on('end', () => resolve(res.statusCode || 0)); },
    );
    req.on('error', reject);
    req.end();
  });
}

beforeAll(async () => {
  const upstreamPort = await freePort();
  upstream = http.createServer((req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ ok: true }));
  });
  await new Promise<void>((r) => upstream.listen(upstreamPort, '127.0.0.1', r));
  proxyPort = await freePort();
  proxy = spawn('python3', ['scripts/whisper_proxy.py', '--host', '127.0.0.1',
    '--port', String(proxyPort), '--upstream', `http://127.0.0.1:${upstreamPort}`],
    { env: { ...process.env, WHISPER_AUTH_TOKEN: TOKEN } });
  for (let i = 0; i < 50; i++) {
    try { await request('/health', TOKEN); return; }
    catch { await new Promise((r) => setTimeout(r, 100)); }
  }
  throw new Error('proxy did not start');
}, 20000);

afterAll(() => { proxy?.kill(); upstream?.close(); });

describe('whisper proxy (real HTTP)', () => {
  it('rejects missing token with 401', async () => {
    expect(await request('/health')).toBe(401);
  });
  it('rejects wrong token with 403', async () => {
    expect(await request('/health', 'wrong')).toBe(403);
  });
  it('forwards with correct token', async () => {
    expect(await request('/health', TOKEN)).toBe(200);
  });
  it('refuses 0.0.0.0 bind', async () => {
    const code = await new Promise<number>((resolve) => {
      const p = spawn('python3', ['scripts/whisper_proxy.py', '--host', '0.0.0.0', '--port', '18767'],
        { env: { ...process.env, WHISPER_AUTH_TOKEN: TOKEN } });
      p.on('exit', (c) => resolve(c ?? -1));
    });
    expect(code).toBe(2);
  });
});
