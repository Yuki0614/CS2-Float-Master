'use strict';

// This helper connects only to the Edge instance launched with FloatLab's own
// profile. It prints a BUFF-only Cookie header once, for the parent process.
const port = Number(process.argv[2]);
const timeoutMs = Math.min(Math.max(Number(process.argv[3]) || 180, 10), 300) * 1000;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function command(socket, method, params = {}) {
  const id = Math.floor(Math.random() * 0x7fffffff);
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      socket.removeEventListener('message', onMessage);
      reject(new Error('CDP timeout'));
    }, 5000);
    function onMessage(event) {
      let response;
      try { response = JSON.parse(String(event.data)); } catch { return; }
      if (response.id !== id) return;
      clearTimeout(timer);
      socket.removeEventListener('message', onMessage);
      if (response.error) reject(new Error('CDP command failed'));
      else resolve(response.result || {});
    }
    socket.addEventListener('message', onMessage);
    socket.send(JSON.stringify({id, method, params}));
  });
}

function connect(url) {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(url);
    const timer = setTimeout(() => reject(new Error('CDP connection timeout')), 5000);
    socket.addEventListener('open', () => { clearTimeout(timer); resolve(socket); }, {once: true});
    socket.addEventListener('error', () => { clearTimeout(timer); reject(new Error('CDP connection failed')); }, {once: true});
  });
}

async function verifyLogin(cookie, userAgent) {
  try {
    const response = await fetch('https://buff.163.com/account/api/user/info', {
      headers: {
        Cookie: cookie,
        Accept: 'application/json, text/plain, */*',
        Referer: 'https://buff.163.com/',
        'User-Agent': userAgent,
      },
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) return false;
    const payload = await response.json();
    return payload && payload.code === 'OK' && payload.data && typeof payload.data === 'object';
  } catch {
    return false;
  }
}

async function main() {
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid port');
  const endpoint = `http://127.0.0.1:${port}/json/version`;
  const version = await (await fetch(endpoint, {signal: AbortSignal.timeout(5000)})).json();
  const url = version.webSocketDebuggerUrl;
  if (typeof url !== 'string' || !/^ws:\/\/(localhost|127\.0\.0\.1):\d+\/devtools\/browser\//.test(url)) {
    throw new Error('Invalid local browser endpoint');
  }
  const socket = await connect(url);
  try {
    if (process.argv[4] === '--probe') {
      await command(socket, 'Storage.getCookies');
      process.stdout.write('cdp-ok');
      await command(socket, 'Browser.close').catch(() => {});
      return;
    }
    const deadline = Date.now() + timeoutMs;
    let lastChecked = '';
    let lastCheckAt = 0;
    while (Date.now() < deadline) {
      const result = await command(socket, 'Storage.getCookies');
      const cookies = (result.cookies || []).filter(item =>
        ['buff.163.com', '.buff.163.com'].includes(item.domain) &&
        typeof item.name === 'string' && typeof item.value === 'string');
      const names = new Set(cookies.map(item => item.name));
      if (names.has('session') && names.has('csrf_token')) {
        const cookie = cookies.map(item => `${item.name}=${item.value}`).join('; ');
        if (cookie !== lastChecked || Date.now() - lastCheckAt >= 15000) {
          lastChecked = cookie;
          lastCheckAt = Date.now();
          if (await verifyLogin(cookie, version['User-Agent'] || 'Mozilla/5.0')) {
            process.stdout.write(JSON.stringify({cookie}));
            await command(socket, 'Browser.close').catch(() => {});
            return;
          }
        }
      }
      await sleep(1500);
    }
    await command(socket, 'Browser.close').catch(() => {});
    throw new Error('Login timeout');
  } finally {
    socket.close();
  }
}

main().catch(() => { process.exitCode = 1; });
