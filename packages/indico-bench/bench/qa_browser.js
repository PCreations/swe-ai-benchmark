// Helper given to the QA agent: a Chromium browser that goes through the sandbox's proxy, so that it can reach the
// application under test (the only host the sandbox allows). Usage: const { browser } = require('./qa_browser');
//   const b = await browser(); const page = await b.newPage(); ...
const { chromium } = require('playwright');
function proxyFromEnv() {
  const raw = process.env.HTTP_PROXY || process.env.http_proxy || process.env.HTTPS_PROXY || process.env.https_proxy;
  if (!raw) return undefined;
  const u = new URL(raw);
  const proxy = { server: `${u.protocol}//${u.host}` };
  if (u.username) proxy.username = decodeURIComponent(u.username);
  if (u.password) proxy.password = decodeURIComponent(u.password);
  return proxy;
}
async function browser(options = {}) {
  const proxy = proxyFromEnv();
  return chromium.launch({ ...(proxy ? { proxy } : {}), ...options });
}
module.exports = { browser };
