# Deploy on one AWS EC2 server (tracker.ameerulathallah.com)

Load assumed: a few hundred visitors, one server. Cost: a `t3.small` (2 GB RAM) plus 20 GB disk, about $17/month.

## 1. Server
1. EC2 > Launch instance: **Ubuntu 24.04**, `t3.small`, 20 GB gp3 disk, new key pair.
2. Security group: allow **22** from your own IP only, and **443** from anywhere. Do not open 80, 3000, 5432 or 8000.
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
docker compose up -d --build
sudo cp deploy/nginx.conf /etc/nginx/conf.d/tracker.conf && sudo nginx -t && sudo systemctl reload nginx
```
Add `VESSELAPI_KEY`, `VESSELFINDER_KEY` and their `*_POLL_ENABLED=true` to `.env` only when you have them, then `docker compose up -d`.

## 4. Check
`curl https://tracker.ameerulathallah.com/health`, then open the site. Logs: `docker compose logs -f worker`.

## Notes
- Back up the `maritime_db` volume (`docker compose exec db pg_dump -U maritime maritime > backup.sql`) now and then. Use EBS snapshots for a lazy full backup.
- The old SQLite data (`backend/data/maritime.db`) is not copied. The server starts empty and fills from AISstream within minutes.
- `/etc/nginx/proxy_params` exists on Debian/Ubuntu nginx. If `nginx -t` fails on it, create the file with the usual `proxy_set_header Host $host; X-Real-IP; X-Forwarded-For; X-Forwarded-Proto` lines.
