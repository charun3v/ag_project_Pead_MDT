# Hospital Production Deployment Guide (Paediatric Oncology MDT)

This guide covers deploying Pead MDT on an on-premise Windows or Linux hospital server supporting up to **1,000 concurrent clinical workstations** across wards, OPD, radiology, pathology, and the MDT conference room.

---

## 1. Recommended Architecture (Up to 1,000 Concurrent Users)

```text
[Ward / Clinic Browsers (HTTPS)]
        │
        ▼ (TLS 1.2/1.3)
[Reverse Proxy: Caddy / IIS ARR / Nginx]
        │  (HTTP on 127.0.0.1:8000, X-Forwarded-Proto: https)
        ▼
[Waitress WSGI Server (config.wsgi:application)]  ──▶ Static assets (WhiteNoise)
        │  (CONN_MAX_AGE=60, threads=16..32 or multi-worker behind proxy)
        ▼
[PostgreSQL 15/16 + PgBouncer (Optional)]  &  [Protected Media Volume]
```

### Why PostgreSQL over SQLite?
- SQLite permits only one writer at a time (`busy_timeout=30s` and `WAL` mitigate brief contention for single-PC / small-team use, NOT hospital-wide concurrency).
- PostgreSQL provides MVCC row-level concurrency, reliable connection reuse (`CONN_MAX_AGE`), and clean online backups (`pg_dump` + Django `dumpdata` JSON snapshots).

---

## 2. PostgreSQL Setup

1. Install PostgreSQL 16 on the hospital server (or dedicated DB host).
2. Create the database and least-privilege user:
   ```sql
   CREATE USER pead_mdt_user WITH PASSWORD 'STRONG_RANDOM_PASSWORD';
   CREATE DATABASE pead_mdt OWNER pead_mdt_user;
   GRANT ALL PRIVILEGES ON DATABASE pead_mdt TO pead_mdt_user;
   ```
3. Configure `.env` (copy from `.env.example`):
   ```ini
   DJANGO_DEBUG=False
   DJANGO_SECRET_KEY=<generate-50-char-random-string>
   DJANGO_ALLOWED_HOSTS=mdt.hospital.local,192.168.x.y
   DJANGO_CSRF_TRUSTED_ORIGINS=https://mdt.hospital.local
   DJANGO_HTTPS=True
   PG_DB=pead_mdt
   PG_USER=pead_mdt_user
   PG_PASSWORD=STRONG_RANDOM_PASSWORD
   PG_HOST=127.0.0.1
   PG_PORT=5432
   PG_CONN_MAX_AGE=60
   ```
4. Initialize schema & migrate existing SQLite data if needed:
   ```powershell
   # Run migrations on PostgreSQL
   python manage.py migrate

   # Optional: migrate from local SQLite -> JSON -> PostgreSQL
   # (Run before setting PG_DB): python manage.py dumpdata --natural-foreign --natural-primary -e contenttypes -e auth.permission --indent 2 > mdt_export.json
   # (Run after setting PG_DB and migrate): python manage.py loaddata mdt_export.json
   ```

---

## 3. Running Waitress + WhiteNoise

1. Collect static files:
   ```powershell
   python manage.py collectstatic --noinput
   ```
2. Start the WSGI server bound to loopback (recommended when terminated by a local TLS proxy) or internal interface:
   ```powershell
   waitress-serve --host=127.0.0.1 --port=8000 --threads=16 --connection-limit=1000 config.wsgi:application
   ```
   Or run `run_production.bat` via Windows Task Scheduler / NSSM Windows Service.
3. For heavier peaks (500–1,000 active sessions), run 2–4 Waitress processes on sequential ports (`8001–8004`) behind Nginx/IIS/Caddy upstream load balancing, optionally fronted by **PgBouncer** (`pool_mode = transaction`) in front of PostgreSQL.

---

## 4. HTTPS Reverse Proxy Example (Caddy)

```caddyfile
mdt.hospital.local {
    tls internal
    reverse_proxy 127.0.0.1:8000 {
        header_up X-Forwarded-Proto https
    }
}
```
Wait for `DJANGO_HTTPS=True` in `.env` so `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, and `HSTS` activate automatically.

---

## 5. Clinical Security & Backups Checklist

- Never run with `DJANGO_DEBUG=True` or commit `.env` / `.secret_key`.
- All uploaded investigation files (`/media/...`) require authenticated login via `protected_media_view`.
- Schedule nightly off-machine copies of both the designated backup folder and PostgreSQL (`pg_dump -Fc pead_mdt`).
- Review `AuditLog` (`Audit Trail` tab) regularly for post-approval consensus revisions (`MDTConsensusVersion`) and account lockouts.
