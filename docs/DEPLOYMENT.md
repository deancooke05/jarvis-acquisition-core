# Deployment and operations

## Native Ubuntu/Debian

Install Python 3.12+, `git`, and `uv` (or use `python -m venv` and pip). Create a dedicated user:

```bash
sudo useradd --system --create-home --home-dir /var/lib/jarvis-acquisition --shell /usr/sbin/nologin jarvis-acq
sudo install -d -o jarvis-acq -g jarvis-acq /opt/jarvis-acquisition-core /var/lib/jarvis-acquisition/{data,logs,backups,downloads,profiles,knowledge}
sudo -u jarvis-acq git clone https://github.com/deancooke05/jarvis-acquisition-core.git /opt/jarvis-acquisition-core
cd /opt/jarvis-acquisition-core
sudo -u jarvis-acq uv sync --frozen
sudo -u jarvis-acq cp .env.example /var/lib/jarvis-acquisition/acquisition.env
sudo -u jarvis-acq cp -R profiles/. /var/lib/jarvis-acquisition/profiles/
sudo -u jarvis-acq cp -R knowledge/. /var/lib/jarvis-acquisition/knowledge/
sudo chmod 600 /var/lib/jarvis-acquisition/acquisition.env
```

Edit the environment file to use absolute persistent paths:

```dotenv
JARVIS_ACQ_DATABASE_URL=sqlite:////var/lib/jarvis-acquisition/data/acquisition.sqlite3
JARVIS_ACQ_LOG_DIR=/var/lib/jarvis-acquisition/logs
JARVIS_ACQ_BACKUP_DIR=/var/lib/jarvis-acquisition/backups
JARVIS_ACQ_DOWNLOAD_DIR=/var/lib/jarvis-acquisition/downloads
JARVIS_ACQ_PROFILE_DIR=/var/lib/jarvis-acquisition/profiles
JARVIS_ACQ_KNOWLEDGE_DIR=/var/lib/jarvis-acquisition/knowledge
```

Copy the reviewed unit and enable it. `ExecStartPre` applies migrations using the protected
environment file before each start:

```bash
sudo cp deploy/systemd/jarvis-acquisition-core.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now jarvis-acquisition-core
sudo systemctl status jarvis-acquisition-core
curl --fail http://127.0.0.1:8788/api/v1/health
```

Keep the default loopback bind. For remote access, use a TLS reverse proxy, an admin token, host
firewall rules, and independent authentication.

## Docker Compose

```bash
cp .env.example .env
docker compose up -d --build
docker compose ps
docker compose exec acquisition-core jarvis-acq health
```

Compose persists all mutable state, including profile and knowledge configuration, in named
volumes and sets `init: true` for signal handling. The entrypoint seeds packaged defaults only
when those configuration volumes are empty; upgrades never silently overwrite live policy. The
container runs as an unprivileged user and has an HTTP health check. Use `docker compose cp` to
copy backup archives out to a second protected location. Do not bake `.env` into an image or
publish port 8788 on an untrusted interface.

## Backup

The built-in SQLite backup uses the SQLite online backup API and includes profile/knowledge YAML
plus a non-secret public-settings snapshot for reconstruction/audit. It excludes `.env`,
credentials, logs, downloads, and AI secrets. Environment values are deliberately not restored;
reconcile the public snapshot with the protected environment file after recovery.

```bash
sudo -u jarvis-acq /opt/jarvis-acquisition-core/.venv/bin/jarvis-acq backup
```

Copy the resulting ZIP to a second protected location. Test restores periodically.

For PostgreSQL, use a least-privilege database account and `pg_dump --format=custom`; profiles and
knowledge remain versioned in Git or can be archived separately.

## Restore

Restore is intentionally explicit and replaces local SQLite/profile/knowledge state:

```bash
sudo systemctl stop jarvis-acquisition-core
sudo -u jarvis-acq /opt/jarvis-acquisition-core/.venv/bin/jarvis-acq restore /var/lib/jarvis-acquisition/backups/BACKUP.zip --confirm
sudo systemctl start jarvis-acquisition-core
curl --fail http://127.0.0.1:8788/api/v1/health
```

Archive paths are checked against traversal, manifest version is verified, and secrets are not
restored because they were never included.

For Compose, copy the archive into the container, stop the service process, run the same explicit
restore command in a one-off container with all named volumes mounted, and restart:

```bash
docker compose cp BACKUP.zip acquisition-core:/app/backups/restore.zip
docker compose stop acquisition-core
docker compose run --rm acquisition-core jarvis-acq restore /app/backups/restore.zip --confirm
docker compose up -d acquisition-core
docker compose exec acquisition-core jarvis-acq health
```

## Upgrade and rollback

1. Back up and record the current Git commit.
2. Fetch the reviewed target commit on a branch or tag.
3. Install dependencies and run lint/tests in a staging clone.
4. Review changes to packaged profiles/knowledge and copy intentional policy updates into the
   persistent configuration directory; never overwrite local policy blindly.
5. Stop the service, run `jarvis-acq init` to apply migrations, then restart and verify health.
6. If application verification fails, stop, return to the recorded commit, restore the pre-upgrade
   backup when a migration changed data, restart, and verify.

```bash
jarvis-acq backup
git rev-parse HEAD
git fetch --tags origin
git switch --detach REVIEWED_TAG
uv sync --frozen
jarvis-acq init
sudo systemctl restart jarvis-acquisition-core
```

Never downgrade a database without its matching backup and reviewed migration path.
