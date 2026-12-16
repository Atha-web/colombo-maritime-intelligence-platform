# Deploy on one AWS EC2 server (tracker.ameerulathallah.com)

Load assumed: a few hundred visitors, one server. Cost: a `t3.small` (2 GB RAM) plus 20 GB disk, about $17/month.

## 1. Server
1. EC2 > Launch instance: **Ubuntu 24.04**, `t3.small`, 20 GB gp3 disk, new key pair.
2. Security group: allow **22** from your own IP only, and **443** only from [Cloudflare's IP ranges](https://www.cloudflare.com/ips/) (one inbound rule per range, IPv4 and IPv6; the list is also at the top of `deploy/nginx.conf`). Do not open 80, 3000, 5432 or 8000.
3. Attach an **Elastic IP** (so the address never changes).
4. SSH in, then: `sudo apt update && sudo apt install -y docker.io docker-compose-v2 nginx git && sudo usermod -aG docker $USER` (log out and in).

## 2. Cloudflare
1. DNS: add an **A** record `tracker` pointing to the Elastic IP. Proxy **on** (orange cloud).
2. SSL/TLS > Overview: set mode to **Full (strict)**.
3. SSL/TLS > Origin Server > Create Certificate (15 years). Save on the server:
   `/etc/ssl/cloudflare/origin.pem` and `/etc/ssl/cloudflare/origin.key` (`chmod 600` the key).

## 3. App
```
git clone <repo> app && cd app && git checkout rebuild
cat > .env <<'ENV'
POSTGRES_PASSWORD=<long random string>
NEXT_PUBLIC_API_BASE_URL=https://tracker.ameerulathallah.com
CORS_ORIGINS=https://tracker.ameerulathallah.com
APP_ENV=production
AISSTREAM_API_KEY=<your key>
ENV
mkdir -p sheets
docker compose up -d --build
sudo cp deploy/proxy.conf /etc/nginx/tracker_proxy.conf
sudo cp deploy/nginx.conf /etc/nginx/conf.d/tracker.conf && sudo nginx -t && sudo systemctl reload nginx
```
Add `VESSELFINDER_KEY` and other provider keys with their `*_POLL_ENABLED=true` to `.env` only when you have them, then `docker compose up -d`.

## Berthing sheets
Put the JCT (`.xls`/`.html`/`.csv`), CICT (`.xlsx`) and SAGT (`.csv`) files in the `sheets/` folder next to `docker-compose.yml`,
for example from your computer: `scp <file> ubuntu@<server-ip>:app/sheets/`. The worker reads the folder every minute and uses
the most recently modified file of each kind. Files must be readable by everyone (`chmod 644`).

## 4. Check
`curl https://tracker.ameerulathallah.com/health`, then open the site. Logs: `docker compose logs -f worker`.

## Notes
- **Traffic:** each open dashboard receives the map every 30 s, about 100 KB compressed (measured with 2,000 ships), roughly
  9 GB a month per dashboard left open all month: about 1.8 TB for 200. The server cost above does not include data transfer;
  check AWS's transfer price and watch actual usage after launch.
- Back up the `maritime_db` volume (`docker compose exec db pg_dump -U maritime maritime > backup.sql`) now and then. Use EBS snapshots for a lazy full backup.
- The old SQLite data (`backend/data/maritime.db`) is not copied. The server starts empty and fills from AISstream within minutes.
- Cloudflare changes its IP ranges occasionally. Update both `deploy/nginx.conf` and the security group when it does.
