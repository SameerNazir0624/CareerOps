import { defineConfig, loadEnv } from 'vite';
import process from 'node:process';

export default defineConfig(({ mode }) => {
  const fileEnv = loadEnv(mode, process.cwd(), '');
  const apiBase = (process.env.VITE_API_BASE ?? fileEnv.VITE_API_BASE)?.trim();
  if (mode === 'production') {
    if (!apiBase) throw new Error('Set VITE_API_BASE to the deployed CareerOps API URL before building for production.');
    let parsed: URL;
    try { parsed = new URL(apiBase); }
    catch { throw new Error('VITE_API_BASE must be an absolute HTTPS URL in production.'); }
    if (parsed.protocol !== 'https:') throw new Error('VITE_API_BASE must use HTTPS in production.');
  }
  return {};
});
