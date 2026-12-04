# LOGOS_Retail_Department — on the VM `logos-squad-b` (172.16.4.127)

GA4 + Search Console → 通販 SEO dashboard (Postgres + FastAPI). Full usage is in `README.md`.
Moved here from the developer's WSL on 2026-12-03 (DB restored from
`backups/retail_dashboard_20261203_1129.dump`, all 50 tables verified against its manifest).
**This VM is now the live copy**: the daily sync runs here; the WSL cron jobs are commented out.

## What runs, and how

| Piece | How it runs |
|---|---|
| Postgres 16 `ga4-gsc-postgres` | Docker, `restart: unless-stopped`, 127.0.0.1:15435, DB ≈ 8.4 GB |
| Dashboard | systemd `retail-dashboard.service` → `webapp/run.sh`, `BIND_HOST=0.0.0.0` (in `.env`), port 8091, log `webapp_server.log` |
| Daily sync | user crontab (`crontab -l`): 07:30 + 12:30 `daily.sh`, Thu 13:00 inspect-pages, Mon 09:00 quota, catch-up `@reboot` and :15/:45 |

```bash
sudo systemctl restart retail-dashboard      # after changing webapp/ code
systemctl status retail-dashboard
tail -f cron.log                             # sync output
docker exec ga4-gsc-postgres psql -U retail -d retail_dashboard   # or psql via 127.0.0.1:15435
```

Link to share: **http://172.16.4.127:8091**. Reachable only from networks the platform firewall
(`platform-vm-lan-guard.service`, `/etc/platform-vm/lan-guard.nft`, root-only, platform team's) allows:
it worked from 172.16.6.x, not from the `twave` Wi-Fi at 10.200.x.x (SSH too). Do not edit that
file; ask the platform team. Accounts: `.venv/bin/python webapp/users.py add <email>` (signup is off).

## Machine facts

- Ubuntu 24.04, 2 vCPU, 3.8 GiB RAM + 4 GiB `/swapfile`, 25 GB disk. Time zone **Asia/Tokyo**
  (it was UTC; cron slots and `daily.sh --catchup` depend on local time).
- `logossqb` has sudo.
- **Outbound only through the proxy** `http://172.24.1.65:3128` (set in `/etc/environment`, which cron reads
  via pam_env). Allowed: Google APIs (analyticsdata, searchconsole, oauth2), Anthropic, Ubuntu apt, Docker Hub.
  **PyPI was blocked** when set up: `.venv` was built offline with
  `~/.retail_setup/uv pip install --offline --no-index --find-links ~/.retail_setup/wheelhouse -r requirements.txt`.
  A new package means putting its wheel into `~/.retail_setup/wheelhouse/` first.
- **`PySocks` is required here**: without it httplib2 (the Search Console client) ignores the proxy,
  connects directly and times out. GA4 (gRPC) uses the proxy without it.
- Google login: `~/.config/gcloud/application_default_credentials.json` (the developer's own
  authorized_user login, copied from WSL). A service account would be better for a shared server.
- Claude Code: `~/.claude/settings.json` sets `HTTPS_PROXY` so desktop SSH sessions reach the API.

## Secrets

`.env`, `config.toml`, `backups/*.dump`, the gcloud credentials file are company-confidential and
git-ignored. Never print them, commit them, or send them anywhere.
