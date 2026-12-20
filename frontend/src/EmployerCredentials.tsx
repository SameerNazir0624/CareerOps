import { FormEvent, useCallback, useEffect, useState } from 'react';
import { KeyRound, ShieldCheck, Trash2 } from 'lucide-react';
import { api } from './api';
import type { EmployerCredential } from './types';

const fmt = (d?: string | null) => (d ? new Date(d).toLocaleString() : 'Never');

export default function EmployerCredentials({ setError }: { setError: (message: string) => void }) {
  const [items, setItems] = useState<EmployerCredential[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [employer, setEmployer] = useState('Amazon');
  const [domain, setDomain] = useState('amazon.work');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.credentials();
      setItems(res.items);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load saved employer credentials.');
    } finally {
      setLoading(false);
    }
  }, [setError]);

  useEffect(() => { void load(); }, [load]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setNotice('');
    try {
      await api.saveCredential({ employer, domain, username, password, enabled: true });
      setPassword('');
      setNotice(`Saved DPAPI-encrypted local credentials for ${employer} (${domain}).`);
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
            <p>Encrypted locally with Windows DPAPI. Passwords are never stored in Neon, frontend state, or API responses.</p>
          </div>
          <span className="settings-status">LOCAL DPAPI VAULT</span>
        </div>
        <div className="profile-disclosure">
          <ShieldCheck size={16} />
          <span>Saved credentials are used only for explicitly authorized domains when automated sign-in is permitted. CareerOps pauses for MFA, OTP, passkeys, or CAPTCHA.</span>
        </div>
        {notice && <div className="success-notice">{notice}</div>}
        <form onSubmit={submit} className="profile-form">
          <div className="filter-grid">
            <label>Employer<input required maxLength={160} value={employer} onChange={e => setEmployer(e.target.value)} placeholder="Amazon" /></label>
            <label>Authorized domain<input required maxLength={200} value={domain} onChange={e => setDomain(e.target.value)} placeholder="amazon.work" /></label>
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
