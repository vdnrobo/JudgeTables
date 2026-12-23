# Переход существующего RoboJudge на GitHub

Для установки в `/srv/robojudge/app` с PostgreSQL-базой и службой `robojudge`. Команды от root; при ошибке остановитесь. Используется прежний `/etc/robojudge.env`, код входа сохраняется.

## 1. Скачать чистые исходники

```bash
test ! -e /srv/robojudge/next
sudo -u robojudge git clone https://github.com/vdnrobo/JudgeTables.git /srv/robojudge/next
```

## 2. Сохранить данные и переключить исходники

```bash
bash <<'BASH'
set -e
systemctl stop robojudge
stamp=$(date +%Y%m%d-%H%M%S)
backup_dir="/srv/robojudge/backups/before-git-$stamp"
install -d -m 700 "$backup_dir"
sudo -u postgres pg_dump -Fc robojudge > "$backup_dir/database.dump"
tar --exclude='./.venv' --exclude='./media' --exclude='./staticfiles' --exclude='./private_imports' -czf "$backup_dir/source.tar.gz" -C /srv/robojudge/app .
tar -czf "$backup_dir/media.tar.gz" -C /srv/robojudge/app media
install -m 600 /etc/robojudge.env "$backup_dir/robojudge.env"
chmod 600 "$backup_dir/"*
previous="/srv/robojudge/previous-$stamp"
test ! -e "$previous"
mv /srv/robojudge/app "$previous"
mv /srv/robojudge/next /srv/robojudge/app
cp -a "$previous/media" /srv/robojudge/app/media
chown -R robojudge:robojudge /srv/robojudge/app
chown root:robojudge /etc/robojudge.env
chmod 640 /etc/robojudge.env
printf 'Резервная копия: %s\nПрежние исходники: %s\n' "$backup_dir" "$previous"
BASH
```

Виртуальное окружение создаётся заново уже по окончательному пути, иначе shebang Gunicorn может ссылаться на временный каталог. Старая папка остаётся для отката. Приватные ZIP-предпросмотры не переносятся.

## 3. Установить зависимости и применить миграции

```bash
sudo -u robojudge python3 -m venv /srv/robojudge/app/.venv
sudo -u robojudge bash <<'APP'
set -e
cd /srv/robojudge/app
set -a
. /etc/robojudge.env
set +a
.venv/bin/python -m pip install -r requirements-lock.txt
.venv/bin/python manage.py shell -c "from django.conf import settings; assert settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'"
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py check
.venv/bin/python manage.py shell -c "from judging.models import AdministratorAccess; from django.core.management import call_command; None if AdministratorAccess.objects.filter(pk=1).exists() else call_command('set_admin_code', generate=True)"
APP
setfacl -m u:www-data:x /srv/robojudge /srv/robojudge/app
setfacl -R -m u:www-data:rX /srv/robojudge/app/staticfiles
install -m 644 /srv/robojudge/app/deploy/robojudge.service /etc/systemd/system/robojudge.service
systemctl daemon-reload
systemctl start robojudge
curl --retry 10 --retry-connrefused --retry-delay 1 --fail -I -H 'Host: rjudge.robo548.ru' -H 'X-Forwarded-Proto: https' http://127.0.0.1:18765/
```

Существующий код не меняется; новый выводится только если он ещё не был настроен. Если ваша служба использовала собственный порт или путь, перенесите эти изменения перед запуском.

Для ZIP до 256 МБ проверьте, что **в HTTPS-server-блоке только RoboJudge** имеется одна строка:

```nginx
include /srv/robojudge/app/deploy/nginx-tools-location.conf;
```

Если строка уже есть, повторно не добавляйте. При изменении выполните `nginx -t`, затем `systemctl reload nginx`. Остальные сайты и их конфигурации не меняйте.

Откройте сайт с Ctrl+F5 и проверьте старые таблицы, вход и ZIP-экспорт. Диагностика: `journalctl -u robojudge -n 100 --no-pager`. Для отката восстанавливайте вместе код, базу и media из одной копии: прежний код после новых миграций запускать нельзя.

Следующие обновления: [Ubuntu — обновление](UBUNTU.md#обновление-существующей-установки).
