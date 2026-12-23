#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ ${EUID} -ne 0 ]]; then
  echo 'Run as root.' >&2
  exit 1
fi

backup_root=/srv/robojudge/backups
install -d -m 700 "$backup_root"
backup_dir=$(mktemp -d "$backup_root/$(date +%Y%m%d-%H%M%S)-XXXXXX")
was_active=$(systemctl is-active robojudge || true)
restart_app() {
  if [[ $was_active == active ]]; then systemctl start robojudge; fi
}
trap restart_app EXIT
if [[ $was_active == active ]]; then systemctl stop robojudge; fi

runuser -u postgres -- pg_dump -Fc robojudge > "$backup_dir/database.dump"
tar -czf "$backup_dir/media.tar.gz" -C /srv/robojudge/app media
tar --exclude='./.venv' --exclude='./media' --exclude='./staticfiles' \
  --exclude='./private_imports' --exclude='./.git' \
  -czf "$backup_dir/source.tar.gz" -C /srv/robojudge/app .
install -m 600 /etc/robojudge.env "$backup_dir/robojudge.env"
git -C /srv/robojudge/app -c safe.directory=/srv/robojudge/app rev-parse HEAD > "$backup_dir/commit.txt"
chmod 600 "$backup_dir/"*
printf 'Backup: %s\n' "$backup_dir"
