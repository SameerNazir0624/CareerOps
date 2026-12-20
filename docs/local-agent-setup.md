# CareerOps Local Windows Agent — Installation & Operations

The Local Windows Agent runs on your Windows PC, owns your Windows DPAPI credential vault and persistent Chrome browser profiles, and polls the CareerOps cloud API over outbound HTTPS. No inbound local port or tunnel is opened.

## 1. Prerequisites & Dependencies

- **OS:** Windows 10/11 (required for Windows DPAPI `CryptProtectData`).
- **Python:** Python 3.12+.
- **Browser:** Google Chrome (`C:\Program Files\Google\Chrome\Application\chrome.exe`) or Microsoft Edge.

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r backend\requirements.txt playwright
```

## 2. Secure Configuration & Storage Locations

- **DPAPI Credential Vault:** `%USERPROFILE%\.careerops\employer_vault.json` (override with `CAREEROPS_VAULT_PATH`). Passwords are encrypted with Windows DPAPI (`dpapi:...`) and bound to your Windows user + machine.
- **Persistent Browser Profiles:** `%USERPROFILE%\.careerops\browser-profiles\<owner_id>\<domain>\` (override with `CAREEROPS_BROWSER_PROFILES_DIR`). Cookies remain local and are never uploaded to Neon or Render.
- **Execution Traces & Screenshots:** `%TEMP%\careerops-browser-runs\<run_id>\`. Emails, phones, and candidate names are redacted from trace logs (`[REDACTED]`).

## 3. Device Pairing & Token Rotation

1. Sign into CareerOps (`https://careerops-seven.vercel.app`).
2. Generate a short-lived (10-minute), one-time pairing code via `POST /api/local-agent/pair`.
3. Exchange the pairing code on your Windows PC:
   ```powershell
   $env:PYTHONPATH="backend"
   .\.venv\Scripts\python.exe -m careerops.local_agent --api-base https://careerops-api-3zxy.onrender.com --pair-code <ONE_TIME_CODE>
   ```
4. To rotate a compromised token: call `POST /api/local-agent/devices/{device_id}/rotate` (immediately invalidates the old token).
5. To revoke a device: call `POST /api/local-agent/devices/{device_id}/revoke`.

## 4. Start, Stop & Restart Recovery

- **Start:**
  ```powershell
  $env:PYTHONPATH="backend"
  .\.venv\Scripts\python.exe -m careerops.local_agent --api-base https://careerops-api-3zxy.onrender.com --device-token <DEVICE_TOKEN>
  ```
- **Stop:** Press `Ctrl+C` in the terminal.
- **Windows Restart Recovery:** Persistent Chrome cookies survive restarts in `~/.careerops/browser-profiles/`. Any in-flight claimed task whose 10-minute lease expires automatically becomes claimable again after restart.

## 5. DPAPI Backup & Recovery Limitations

Windows DPAPI encrypts secrets using keys tied to your current Windows user account and machine. Copying `employer_vault.json` to another PC (or after a full Windows OS reinstall) will **not** decrypt; re-pair the new PC and re-enter employer credentials locally.
