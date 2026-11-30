'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {steamNetworkOptions, steamErrorMessage} = require('./network');

const registry = server => () => `
    ProxyEnable    REG_DWORD    0x1
    ProxyServer    REG_SZ    ${server}
`;

test('enabled Windows proxy routes Steam through port 443 WebSockets', () => {
  assert.deepEqual(steamNetworkOptions({env: {}, platform: 'win32', readRegistry: registry('127.0.0.1:7890')}), {
    httpProxy: 'http://127.0.0.1:7890/', webCompatibilityMode: true,
  });
});

test('per-protocol registry proxy uses HTTPS entry', () => {
  assert.equal(steamNetworkOptions({env: {}, platform: 'win32', readRegistry: registry('http=localhost:8080;https=localhost:7890')}).httpProxy,
    'http://localhost:7890/');
});

test('disabled or unavailable Windows proxy preserves direct connection', () => {
  assert.deepEqual(steamNetworkOptions({env: {}, platform: 'win32', readRegistry: () => 'ProxyEnable REG_DWORD 0x0\nProxyServer REG_SZ localhost:7890'}), {});
  assert.deepEqual(steamNetworkOptions({env: {}, platform: 'win32', readRegistry: () => { throw new Error('registry unavailable'); }}), {});
  assert.deepEqual(steamNetworkOptions({env: {}, platform: 'linux', readRegistry: () => { throw new Error('should not read registry'); }}), {});
});

test('explicit SOCKS proxy overrides Windows proxy', () => {
  assert.deepEqual(steamNetworkOptions({env: {FLOAT_GC_PROXY: 'socks5://localhost:1080'}, platform: 'win32', readRegistry: registry('localhost:7890')}), {
    socksProxy: 'socks5://localhost:1080', webCompatibilityMode: true,
  });
});

test('environment proxy is supported and direct override suppresses all proxy settings', () => {
  assert.equal(steamNetworkOptions({env: {HTTPS_PROXY: 'http://localhost:7890'}, platform: 'linux'}).httpProxy, 'http://localhost:7890/');
  assert.deepEqual(steamNetworkOptions({env: {FLOAT_GC_PROXY: 'direct', HTTPS_PROXY: 'http://localhost:7890'}, platform: 'win32', readRegistry: registry('localhost:7890')}), {});
});

test('network failures explain retry while preserving Steam authentication errors', () => {
  assert.match(steamErrorMessage(new Error('Client network socket disconnected before secure TLS connection was established')), /检查网络及系统代理/);
  assert.equal(steamErrorMessage(new Error('InvalidPassword')), 'InvalidPassword');
});
