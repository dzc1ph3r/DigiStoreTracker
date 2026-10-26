# Android Copilot on the DigiBytes VPS

The Android app can connect to this API over HTTPS. The API uses the DigiBytes
SQLite ledger on the VPS and the VPS Ollama service. It does not sync the
phone's local ledger; answers and approved AI actions refer to the VPS ledger.
Pairing is approved only by the owner's already paired private Telegram chat.

## Requirements

- A DNS A record for `ai.digibytes.ink` pointing to the VPS public IP
  `172.187.177.252`.
- Caddy or another reverse proxy with a valid HTTPS certificate.
- The DigiBytes VPS database readable and writable by the `digibytes` service user.
- Ollama running on the VPS and signed in if using an Ollama cloud model.

Do not expose port 8765 publicly or use plain HTTP from Android. The API binds
to loopback. Android stores its random bearer token encrypted with Android
Keystore. The server stores only a SHA-256 token hash. Keep the API database
(`store.mobile-api.sqlite3`) private alongside the ledger.

## Install and run

Install the updated repository into the existing VPS virtual environment:

```sh
sudo -u digibytes /opt/digibytes/venv/bin/pip install -e /opt/digibytes/app
sudo systemctl restart digibytes-telegram
```

Restarting Telegram loads the `/pairapp`, `/apps`, and `/unpairapp` commands.

Create `/etc/systemd/system/digibytes-mobile-api.service`:

```ini
[Unit]
Description=DigiBytes Android Copilot API
After=network-online.target

[Service]
Type=simple
User=digibytes
Group=digibytes
WorkingDirectory=/opt/digibytes/app
Environment=DIGIBYTES_AI_MODEL=gemma4:31b-cloud
Environment=DIGIBYTES_AI_ENDPOINT=http://127.0.0.1:11434
ExecStart=/opt/digibytes/venv/bin/python -m digibytes.mobile_api --database /var/lib/digibytes/data/digibytes/store.sqlite3 --allow-cloud
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/digibytes/data/digibytes

[Install]
WantedBy=multi-user.target
```

Adjust the database path to the exact path used by the Telegram service. Install
and start the service:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now digibytes-mobile-api
sudo systemctl status digibytes-mobile-api --no-pager
```

Configure Caddy with the Android app's built-in server hostname and HTTPS port:

```caddy
https://ai.digibytes.ink:8443 {
    tls {
        issuer acme {
            disable_tlsalpn_challenge
        }
    }
    reverse_proxy 127.0.0.1:8765
}
```

Allow inbound TCP 80 and 8443 in Azure and the Windows firewall. Caddy uses the
HTTP-01 challenge on port 80 and serves HTTPS on 8443; port 443 can remain
assigned to ScreenConnect. For WSL 2 on a Windows VM, forward Windows NIC port
80 to WSL port 80 and Windows NIC port 8443 to WSL port 8443. Keep API port 8765
private. Verify `https://ai.digibytes.ink:8443/health` returns a JSON health
response.

## Pair the Android app

1. Install the rebuilt APK; the DigiBytes HTTPS address is built in.
2. In the AI screen, tap **Connect and start pairing**. The app keeps the returned device token in Android
   Keystore and displays a short-lived code.
3. In the owner's private Telegram chat, send `/pairapp CODE`.
4. Tap **Check pairing**. The app switches AI requests to the VPS after approval.
5. Use `/apps` to list devices and `/unpairapp DEVICE_ID` to revoke one. The app's
   **Disconnect VPS** action also revokes its device token.

## Pair the Linux or Windows desktop app

The desktop Copilot includes the VPS address and defaults to the DigiBytes VPS
provider. No hostname, Ollama endpoint, or AI API key is needed on the desktop.
Install the updated Linux or Windows application, open **AI**, and choose
**Connect and start pairing**. Send the displayed `/pairapp CODE` command to the
owner's private DigiBytes Telegram bot, then choose **Check pairing**. The
device token is kept in the operating system credential store (Secret Service
or KWallet on Linux; Windows Credential Manager through keyring on Windows).
Unlock the desktop keyring if prompted. Use **Disconnect VPS** to revoke that
computer's token. Each desktop install pairs as its own device.

VPS questions and approved AI actions use the VPS ledger. They do not read or
change that desktop's local ledger. Binance and Bybit API keys remain local to
the desktop and continue to power their existing read-only live balance panels;
they are never sent to the AI server.

The app asks for permission before sending a question to the VPS. The Copilot
uses minimized tool results, but a cloud Ollama model still receives the
question and required business context. Ledger edits on the phone are separate
from the VPS ledger until a future data-sync feature is added.
