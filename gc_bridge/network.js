'use strict';

const {execFileSync} = require('node:child_process');

function normalizeProxy(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  const url = new URL(raw.includes('://') ? raw : `http://${raw}`);
  if (!['http:', 'https:', 'socks:', 'socks4:', 'socks4a:', 'socks5:', 'socks5h:'].includes(url.protocol)) {
    throw new Error('Steam GC 代理地址必须使用 HTTP、HTTPS 或 SOCKS 协议');
  }
  return url.href;
}

function windowsProxy(readRegistry = execFileSync) {
  try {
    const output = readRegistry('reg.exe', [
      'query', 'HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings'
    ], {encoding: 'utf8', windowsHide: true, timeout: 3000});
    const enabled = output.match(/\bProxyEnable\s+REG_DWORD\s+(0x[0-9a-f]+|\d+)/i);
    if (!enabled || Number(enabled[1]) !== 1) return '';
    const server = output.match(/\bProxyServer\s+REG_SZ\s+([^\r\n]+)/i)?.[1]?.trim();
    if (!server) return '';
    if (!server.includes('=')) return normalizeProxy(server);
    const entries = Object.fromEntries(server.split(';').map(entry => {
      const index = entry.indexOf('=');
      return [entry.slice(0, index).trim().toLowerCase(), entry.slice(index + 1).trim()];
    }));
    if (entries.https || entries.http) return normalizeProxy(entries.https || entries.http);
    return entries.socks ? normalizeProxy(`socks5://${entries.socks}`) : '';
  } catch (_) {
    return '';
  }
}

function steamNetworkOptions({env = process.env, platform = process.platform, readRegistry = execFileSync} = {}) {
  if (env.FLOAT_GC_PROXY?.trim().toLowerCase() === 'direct') return {};
  const explicit = env.FLOAT_GC_PROXY || env.HTTPS_PROXY || env.https_proxy || env.ALL_PROXY || env.all_proxy || env.HTTP_PROXY || env.http_proxy;
  const proxy = explicit ? normalizeProxy(explicit) : platform === 'win32' ? windowsProxy(readRegistry) : '';
  if (!proxy) return {};
  return {
    [proxy.startsWith('socks') ? 'socksProxy' : 'httpProxy']: proxy,
    webCompatibilityMode: true,
  };
}

function steamErrorMessage(error) {
  const detail = error.message || 'Steam 连接失败';
  if (/TLS connection|ECONNRESET|ETIMEDOUT|ENOTFOUND|ECONNREFUSED|Proxy CONNECT|socket hang up/i.test(detail)) {
    return `连接 Steam 服务器失败，请检查网络及系统代理后重试（${detail}）`;
  }
  return detail;
}

module.exports = {steamNetworkOptions, steamErrorMessage};
