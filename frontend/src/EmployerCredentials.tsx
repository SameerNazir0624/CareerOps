import { FormEvent, useCallback, useEffect, useState } from 'react';
import { KeyRound, ShieldCheck, Trash2 } from 'lucide-react';
import { api } from './api';
import type { EmployerCredential, LocalDevice } from './types';

const fmt = (d?: string | null) => (d ? new Date(d).toLocaleString() : 'Never');

const isDeviceOnline = (d: LocalDevice): boolean => {
  if (d.revoked) return false;
  if (typeof d.online === 'boolean') return d.online;
  if (!d.last_seen_at) return false;
  const ts = Date.parse(d.last_seen_at);
  return Number.isFinite(ts) && Date.now() - ts < 5 * 60 * 1000;
};

function bytesToBase64(bytes: Uint8Array): string {
  let out = '';
  for (let i = 0; i < bytes.length; i++) out += String.fromCharCode(bytes[i]);
  return btoa(out);
}

async function sealCredentialForDevice(device: LocalDevice, payload: Record<string, unknown>): Promise<string> {
  if (!device.public_key_spki) {
    throw new Error('Selected Windows Local Agent has not registered its public encryption key yet.');
  }
  const binary = atob(device.public_key_spki);
  const der = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) der[i] = binary.charCodeAt(i);
  const rsaKey = await window.crypto.subtle.importKey(
    'spki',
    der.buffer,
    { name: 'RSA-OAEP', hash: 'SHA-256' },
    false,
    ['encrypt'],
  );
  const aesKey = await window.crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, true, ['encrypt']);
  const rawAes = new Uint8Array(await window.crypto.subtle.exportKey('raw', aesKey));
  const iv = window.crypto.getRandomValues(new Uint8Array(12));
  const encoded = new TextEncoder().encode(JSON.stringify(payload));
  const ct = new Uint8Array(await window.crypto.subtle.encrypt({ name: 'AES-GCM', iv }, aesKey, encoded));
  const ek = new Uint8Array(await window.crypto.subtle.encrypt({ name: 'RSA-OAEP' }, rsaKey, rawAes));
  const envelope = JSON.stringify({
    v: 1,
    ek: bytesToBase64(ek),
    iv: bytesToBase64(iv),
    ct: bytesToBase64(ct),
  });
  return bytesToBase64(new TextEncoder().encode(envelope));
}

export default function EmployerCredentials({ setError }: { setError: (message: string) => void }) {
  const [items, setItems] = useState<EmployerCredential[]>([]);
  const [devices, setDevices] = useState<LocalDevice[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [employer, setEmployer] = useState('Amazon');
  const [domain, setDomain] = useState('atoz-login.amazon.work');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [credRes, devRes] = await Promise.all([api.credentials(), api.localDevices()]);
      setItems(credRes.items);
      setDevices(devRes.items);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load saved employer credentials.');
    } finally {
      setLoading(false);
    }
  }, [setError]);

  useEffect(() => { void load(); }, [load]);

  const sealedTarget = devices.find(d => isDeviceOnline(d) && d.public_key_spki && d.key_fingerprint);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setNotice('');
    try {
      if (!sealedTarget || !sealedTarget.key_fingerprint) {
        throw new Error('No online Windows Local Agent with a registered public encryption key is available. Start the updated Local Agent on your Windows PC first.');
      }
      const nonce = window.crypto.randomUUID();
      const expires_at = new Date(Date.now() + 90_000).toISOString();
      const normDomain = domain.trim().toLowerCase();
      const ciphertext_b64 = await sealCredentialForDevice(sealedTarget, {
        nonce,
        owner_id: 'self',
        device_id: sealedTarget.id,
        action: 'upsert',
        employer: employer.trim(),
        domain: normDomain,
        username: username.trim(),
        password,
        enabled: true,
        expires_at,
      });
      await api.saveSealedCredential({
        device_id: sealedTarget.id,
        action: 'upsert',
        domain: normDomain,
        nonce,
        expires_at,
        key_fingerprint: sealedTarget.key_fingerprint,
        ciphertext_b64,
      });
      setPassword('');
      setNotice(`End-to-end encrypted in browser and saved to DPAPI vault on ${sealedTarget.device_name} for ${employer} (${normDomain}).`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save credentials.');
    } finally {
      setBusy(false);
    }
  };

  const toggle = async (item: EmployerCredential) => {
    setBusy(true);
    try {
      await api.updateCredential(item.id, { enabled: !item.enabled });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not update credential.');
    } finally {
      setBusy(false);
    }
  };

  const remove = async (item: EmployerCredential) => {
    setBusy(true);
    try {
      await api.deleteCredential(item.id);
      setNotice(`Deleted local credentials for ${item.employer}.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not delete credential.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="knowledge-page">
      <section className="panel knowledge-panel">
        <div className="panel-head">
          <div>
            <h3>Employer Credentials &amp; Browser Sessions</h3>
            <p>Encrypted in your browser using your Windows Local Agent&apos;s RSA-OAEP public key, relayed as ciphertext only, and stored in Windows DPAPI. Render and Neon never receive plaintext passwords.</p>
          </div>
          <span className={`settings-status ${sealedTarget ? '' : 'off'}`}>
            {sealedTarget ? 'E2E ENCRYPTED · READY' : 'AGENT KEY UNAVAILABLE'}
          </span>
        </div>
        <div className="profile-disclosure">
          <ShieldCheck size={16} />
          <span>{sealedTarget ? `Encrypting for ${sealedTarget.device_name} (key fingerprint ${sealedTarget.key_fingerprint?.slice(0, 12)}…). ` : 'Start your paired Windows Local Agent so it registers its public key before saving credentials. '}CareerOps pauses for MFA, OTP, passkeys, or CAPTCHA.</span>
        </div>
        {notice && <div className="success-notice">{notice}</div>}
        <form onSubmit={submit} className="profile-form">
          <div className="filter-grid">
            <label>Employer<input required maxLength={160} value={employer} onChange={e => setEmployer(e.target.value)} placeholder="Amazon" /></label>
            <label>Authorized domain<input required maxLength={200} list="authorized-domains" value={domain} onChange={e => setDomain(e.target.value)} placeholder="atoz-login.amazon.work" />
              <datalist id="authorized-domains">
                <option value="atoz-login.amazon.work" />
                <option value="amazon.work" />
                <option value="amazon.jobs" />
                <option value="job-boards.greenhouse.io" />
                <option value="jobs.lever.co" />
                <option value="jobs.ashbyhq.com" />
              </datalist>
            </label>
            <label>Username / email<input required maxLength={255} value={username} onChange={e => setUsername(e.target.value)} placeholder="you@example.com" /></label>
            <label>Password<input type="password" required maxLength={512} value={password} onChange={e => setPassword(e.target.value)} placeholder="Stored encrypted locally" /></label>
          </div>
          <button className="primary-button" disabled={busy}>{busy ? 'Saving…' : 'Save encrypted credential'}</button>
        </form>
      </section>

      <section className="panel knowledge-panel">
        <div className="panel-head">
          <div><h3>Saved portal sessions</h3><p>{items.length} configured</p></div>
        </div>
        {loading ? <div className="loading">Loading credentials…</div> : items.length === 0 ? (
          <div className="knowledge-empty"><KeyRound size={20} /><b>No employer credentials saved</b><span>Add credentials above or sign in manually when prompted by a portal.</span></div>
        ) : (
          <div className="knowledge-doc-list">
            {items.map(item => (
              <article className="knowledge-doc" key={item.id}>
                <div className="knowledge-doc-icon"><KeyRound size={17} /></div>
                <div className="knowledge-doc-info">
                  <b>{item.employer} · {item.domain}</b>
                  <small>Account: {item.username_masked} · {item.enabled ? 'Enabled' : 'Disabled'}</small>
                  <small>Session: {item.session_status.replaceAll('_', ' ')} · Persistent profile: {item.browser_profile_exists ? 'Active' : 'Not initialized'} · Last auth: {fmt(item.last_authenticated_at)}</small>
                </div>
                <div className="knowledge-doc-actions">
                  <button className="secondary-button" disabled={busy} onClick={() => void toggle(item)}>{item.enabled ? 'Disable' : 'Enable'}</button>
                  <button className="icon-button" aria-label={`Delete ${item.employer}`} disabled={busy} onClick={() => void remove(item)}><Trash2 size={15} /></button>
                </div>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
