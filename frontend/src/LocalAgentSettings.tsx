import { FormEvent, useCallback, useEffect, useState } from 'react';
import { Check, Copy, Laptop, RefreshCw, RotateCw, ShieldAlert, ShieldCheck, Trash2, X } from 'lucide-react';
import { api } from './api';
import type { LocalDevice, LocalPairingCode } from './types';

const apiOrigin = (() => {
  const raw = (import.meta.env.VITE_API_BASE as string | undefined) ?? 'http://localhost:8000/api';
  return raw.replace(/\/api\/?$/, '');
})();

const stamp = (value?: string | null) => (value ? new Date(value).toLocaleString() : 'Never');

const isDeviceOnline = (d: LocalDevice): boolean => {
  if (d.revoked) return false;
  if (typeof d.online === 'boolean') return d.online;
  if (!d.last_seen_at) return false;
  const ts = Date.parse(d.last_seen_at);
  return Number.isFinite(ts) && Date.now() - ts < 5 * 60 * 1000;
};

export default function LocalAgentSettings() {
  const [devices, setDevices] = useState<LocalDevice[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [deviceName, setDeviceName] = useState('Windows Workstation');
  const [pairing, setPairing] = useState<LocalPairingCode | null>(null);
  const [copied, setCopied] = useState<'code' | 'cmd' | null>(null);

  const loadDevices = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    setError('');
    try {
      const res = await api.localDevices();
      setDevices(res.items);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not load Local Agent devices.');
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadDevices();
    const timer = window.setInterval(() => {
      void loadDevices(true);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [loadDevices]);

  const activeDevices = devices.filter(d => !d.revoked);
  const onlineDevice = activeDevices.find(isDeviceOnline);
  const latestDevice = activeDevices[0] ?? devices[0] ?? null;

  const statusLabel = error
    ? 'Error'
    : onlineDevice
      ? 'Connected'
      : pairing
        ? 'Pairing'
        : activeDevices.length > 0
          ? 'Paired (Offline)'
          : devices.length > 0
            ? 'Revoked'
            : 'Not connected';

  const statusTone =
    statusLabel === 'Connected'
      ? ''
      : statusLabel === 'Pairing' || statusLabel === 'Paired (Offline)'
        ? 'warn'
        : 'off';

  const handlePair = async (event: FormEvent) => {
    event.preventDefault();
    const cleanName = deviceName.trim() || 'Windows Workstation';
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const code = await api.pairLocalDevice(cleanName);
      setPairing(code);
      setNotice(`One-time pairing code generated for ${code.device_name}. Expires in 10 minutes.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not generate pairing code.');
    } finally {
      setBusy(false);
    }
  };

  const handleRotate = async (device: LocalDevice) => {
    if (!window.confirm(`Rotate bearer token for "${device.device_name}"? The existing token on that PC will stop working immediately.`)) {
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await api.rotateLocalDevice(device.id);
      setNotice(`Token rotated for ${device.device_name}. Previous token invalidated; re-pair or update the local agent on your Windows machine.`);
      await loadDevices();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not rotate device token.');
    } finally {
      setBusy(false);
    }
  };

  const handleRevoke = async (device: LocalDevice) => {
    if (!window.confirm(`Revoke "${device.device_name}"? This device will immediately lose access to CareerOps tasks and resumes.`)) {
      return;
    }
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await api.revokeLocalDevice(device.id);
      setNotice(`Revoked ${device.device_name}.`);
      await loadDevices();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not revoke device.');
    } finally {
      setBusy(false);
    }
  };

  const copyText = async (value: string, kind: 'code' | 'cmd') => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(kind);
      window.setTimeout(() => setCopied(null), 2000);
    } catch {
      setError('Clipboard copy failed. Copy the value manually.');
    }
  };

  const pairCommand = pairing
    ? `$env:PYTHONPATH="backend"; .\\.venv\\Scripts\\python.exe -m careerops.local_agent --api-base ${apiOrigin} --pair-code ${pairing.pairing_code}`
    : `$env:PYTHONPATH="backend"; .\\.venv\\Scripts\\python.exe -m careerops.local_agent --api-base ${apiOrigin} --pair-code <ONE_TIME_CODE>`;

  const hasScope = (scope: string) =>
    Boolean(onlineDevice && onlineDevice.scopes.split(',').includes(scope));

  const capabilities = [
    {
      label: 'Poll for authorized tasks',
      available: hasScope('tasks:read') && hasScope('tasks:report'),
      detail: hasScope('tasks:read') ? 'Confirmed by online device scopes' : 'Requires an online paired Windows device',
    },
    {
      label: 'Retrieve active resume',
      available: hasScope('documents:read'),
      detail: hasScope('documents:read') ? 'Confirmed by online device scopes' : 'Requires an online paired Windows device',
    },
    {
      label: 'Open a visible browser',
      available: Boolean(onlineDevice),
      detail: onlineDevice ? 'Windows Playwright Chrome agent online' : 'Not confirmed until Windows agent polls online',
    },
    {
      label: 'Reuse local employer sessions',
      available: Boolean(onlineDevice),
      detail: onlineDevice ? 'Local DPAPI & Chrome profile directory on Windows PC' : 'Not confirmed until Windows agent polls online',
    },
  ];

  return (
    <div className="knowledge-page">
      <section className="panel knowledge-overview">
        <div className="panel-head">
          <div>
            <h2>Local Windows Agent</h2>
            <p>
              Runs on your Windows machine, owns your DPAPI credential vault and persistent Chrome profiles, and polls CareerOps over outbound HTTPS.
            </p>
          </div>
          <div className="workflow-actions">
            <span className={`settings-status ${statusTone}`}>{statusLabel.toUpperCase()}</span>
            <button type="button" className="secondary-button" disabled={loading || busy} onClick={() => void loadDevices()}>
              <RefreshCw size={14} /> Refresh
            </button>
          </div>
        </div>

        <div className="knowledge-metrics">
          <div>
            <b>{statusLabel}</b>
            <span>Connection status</span>
          </div>
          <div>
            <b title={latestDevice?.device_name ?? 'None'}>{latestDevice?.device_name ?? 'None paired'}</b>
            <span>Device name</span>
          </div>
          <div>
            <b>{stamp(latestDevice?.last_seen_at)}</b>
            <span>Last seen</span>
          </div>
          <div>
            <b>Windows 10/11 · Local Agent</b>
            <span>Target platform</span>
          </div>
          <div>
            <b>{activeDevices.length}</b>
            <span>Active paired devices</span>
          </div>
        </div>
      </section>

      {error && (
        <div className="knowledge-alert error" role="alert">
          <ShieldAlert size={16} />
          <span>{error}</span>
          <button type="button" onClick={() => setError('')}>Dismiss</button>
        </div>
      )}
      {notice && (
        <div className="knowledge-alert success" role="status">
          <Check size={16} />
          <span>{notice}</span>
          <button type="button" onClick={() => setNotice('')}>Dismiss</button>
        </div>
      )}

      <section className="panel knowledge-panel">
        <div className="panel-head">
          <div>
            <h3>Pair your Windows computer</h3>
            <p>The local agent runs on your Windows PC and allows CareerOps to operate a visible browser locally. Persistent device tokens, employer passwords, OTPs, and browser cookies are never exposed or stored in the cloud.</p>
          </div>
        </div>

        <form className="local-pair-form" onSubmit={handlePair}>
          <label>
            Device name
            <input
              value={deviceName}
              onChange={e => setDeviceName(e.target.value)}
              maxLength={80}
              placeholder="Windows Workstation"
              required
            />
          </label>
          <button type="submit" className="primary-button" disabled={busy}>
            <Laptop size={15} /> {busy ? 'Generating…' : 'Generate pairing code'}
          </button>
        </form>

        {pairing && (
          <div className="pairing-box" role="region" aria-label="One-time pairing code">
            <div className="pairing-code-row">
              <div>
                <small>ONE-TIME PAIRING CODE (VALID 10 MINUTES · EXPIRES {stamp(pairing.expires_at)})</small>
                <code className="pairing-code">{pairing.pairing_code}</code>
              </div>
              <button type="button" className="secondary-button" onClick={() => void copyText(pairing.pairing_code, 'code')}>
                {copied === 'code' ? <Check size={14} /> : <Copy size={14} />}
                {copied === 'code' ? 'Copied' : 'Copy Code'}
              </button>
            </div>
            <p className="knowledge-note">
              This code expires after 10 minutes and can only be used once. Run this command in PowerShell on your Windows PC:
            </p>
            <div className="pairing-cmd-row">
              <code>{pairCommand}</code>
              <button type="button" className="secondary-button" onClick={() => void copyText(pairCommand, 'cmd')}>
                {copied === 'cmd' ? <Check size={14} /> : <Copy size={14} />}
                {copied === 'cmd' ? 'Copied' : 'Copy command'}
              </button>
            </div>
          </div>
        )}

        <details className="local-setup-details">
          <summary>Windows installation &amp; setup steps</summary>
          <ol className="local-setup-steps">
            <li>Install Python 3.12+ and Google Chrome on your Windows PC.</li>
            <li>Create a virtual environment and install dependencies: <code>python -m venv .venv; .\.venv\Scripts\pip.exe install -r backend\requirements.txt playwright</code></li>
            <li>Click <b>Pair this computer</b> above and run the pairing command in PowerShell.</li>
            <li>Credentials remain encrypted locally with Windows DPAPI (<code>%USERPROFILE%\.careerops\employer_vault.json</code>) and Chrome profiles stay on your PC.</li>
          </ol>
        </details>
      </section>

      <section className="panel knowledge-panel">
        <div className="panel-head">
          <div>
            <h3>Paired devices</h3>
            <p>Manage authorized Windows machines. Rotating a token invalidates the previous token immediately; revoking blocks all future polling.</p>
          </div>
        </div>
        {loading ? (
          <div className="loading"><span className="spinner" />Loading paired devices…</div>
        ) : devices.length === 0 ? (
          <div className="knowledge-empty">
            <Laptop size={22} />
            <b>No devices paired</b>
            <span>Click “Pair this computer” above to connect your Windows machine.</span>
          </div>
        ) : (
          <div className="knowledge-doc-list">
            {devices.map(device => (
              <article key={device.id} className="knowledge-doc">
                <div className="knowledge-doc-icon">
                  <Laptop size={17} />
                </div>
                <div className="knowledge-doc-info">
                  <b>
                    {device.device_name}{' '}
                    <span className={`device-badge ${device.revoked ? 'revoked' : isDeviceOnline(device) ? 'online' : 'offline'}`}>
                      {device.revoked ? 'Revoked' : isDeviceOnline(device) ? 'Online' : 'Offline'}
                    </span>
                  </b>
                  <small>Scopes: {device.scopes}</small>
                  <small>Paired {stamp(device.created_at)} · Last seen {stamp(device.last_seen_at)}</small>
                </div>
                <div className="knowledge-doc-actions">
                  {!device.revoked && (
                    <>
                      <button type="button" className="secondary-button" disabled={busy} onClick={() => void handleRotate(device)}>
                        <RotateCw size={13} /> Rotate token
                      </button>
                      <button type="button" className="secondary-button danger-button" disabled={busy} onClick={() => void handleRevoke(device)}>
                        <Trash2 size={13} /> Revoke
                      </button>
                    </>
                  )}
                </div>
              </article>
            ))}
          </div>
        )}
      </section>

      <section className="panel knowledge-panel">
        <div className="panel-head">
          <div>
            <h3>Agent capabilities</h3>
            <p>Capabilities are marked available only when confirmed by an online paired Windows device.</p>
          </div>
        </div>
        <div className="capability-grid">
          {capabilities.map(cap => (
            <article key={cap.label} className="capability-card">
              <div className="capability-head">
                {cap.available ? <ShieldCheck size={16} className="cap-ok" /> : <X size={16} className="cap-off" />}
                <b>{cap.label}</b>
                <span className={`settings-status ${cap.available ? '' : 'off'}`}>
                  {cap.available ? 'CONFIRMED' : 'UNAVAILABLE'}
                </span>
              </div>
              <small>{cap.detail}</small>
            </article>
          ))}
        </div>
      </section>
    </div>
  );
}
