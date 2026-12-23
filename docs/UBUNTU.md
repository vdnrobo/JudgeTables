# Установка JudgeTables на Ubuntu

Репозиторий: https://github.com/vdnrobo/JudgeTables. Приложение называется RoboJudge; системный пользователь, каталог и служба сохраняют имя `robojudge`.

Инструкция рассчитана на Ubuntu 24.04 LTS, Python 3.12, PostgreSQL, Gunicorn и Nginx. На сервере с другими сайтами добавляется отдельный виртуальный хост, Gunicorn слушает только `127.0.0.1:18765`. Не удаляйте существующие конфигурации Nginx. Для уже установленного RoboJudge используйте раздел «Обновление», а не создание новой базы.

## 1. Пакеты и домен

Войдите на сервер по SSH. Далее команды от root (`sudo -i`). Укажите выделенный домен:

```bash
export ROBOJUDGE_DOMAIN='rjudge.robo548.ru'
apt update
apt install -y python3-venv python3-pip postgresql nginx git acl certbot python3-certbot-nginx
```

DNS-запись A домена должна указывать на этот сервер. Порты 80 и 443 должны быть доступны извне. Существующие правила firewall и другие сайты не удаляйте.

## 2. Исходники и окружение

Если пользователь или каталог уже существуют, остановитесь и перейдите к обновлению.

```bash
useradd --system --create-home --home-dir /srv/robojudge --shell /usr/sbin/nologin robojudge
sudo -u robojudge git clone https://github.com/vdnrobo/JudgeTables.git /srv/robojudge/app
sudo -u robojudge python3 -m venv /srv/robojudge/app/.venv
sudo -u robojudge /srv/robojudge/app/.venv/bin/python -m pip install -r /srv/robojudge/app/requirements-lock.txt
```

Оба шрифта и файлы оформления уже в репозитории. Сведения о лицензиях: [FONTS.md](FONTS.md).

## 3. PostgreSQL и секреты

Создание базы выполняется один раз:

```bash
sudo -u postgres createuser --no-createdb --no-createrole --no-superuser robojudge
sudo -u postgres createdb --owner=robojudge robojudge
python3 <<'PY'
import grp, os, secrets, subprocess
from pathlib import Path
domain = os.environ['ROBOJUDGE_DOMAIN']
path = Path('/etc/robojudge.env')
if path.exists():
    raise SystemExit('/etc/robojudge.env уже существует; не перезаписывайте рабочие секреты.')
password = secrets.token_hex(24)
subprocess.run(['runuser','-u','postgres','--','psql','-v','ON_ERROR_STOP=1','-d','postgres'],
    input=f"ALTER ROLE robojudge WITH PASSWORD '{password}';\n", text=True, check=True)
text = '\n'.join([
    'DJANGO_DEBUG=0',
    "DJANGO_SITE_NAME='JudgeTables'",
    f"DJANGO_SECRET_KEY='{secrets.token_urlsafe(64)}'",
    f'DJANGO_ALLOWED_HOSTS={domain}',
    f'DJANGO_CSRF_TRUSTED_ORIGINS=https://{domain}',
    f'DATABASE_URL=postgresql://robojudge:{password}@127.0.0.1:5432/robojudge',
    'DJANGO_SECURE_SSL_REDIRECT=0', '',
])
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
with os.fdopen(fd,'w') as output:
    output.write(text)
os.chown(path, 0, grp.getgrnam('robojudge').gr_gid)
os.chmod(path, 0o640)
print('Секреты сохранены в /etc/robojudge.env')
PY
```

Пароли не выводятся в терминал. Файл читают root и группа robojudge. Символы в значениях, записанных вручную, заключайте в одинарные кавычки: файл также читается Bash. Пока выпускается HTTPS-сертификат, перенаправление Django временно отключено.

## 4. Миграции, статика и код администратора

```bash
sudo -u robojudge bash <<'APP'
set -e
cd /srv/robojudge/app
set -a
. /etc/robojudge.env
set +a
.venv/bin/python manage.py shell -c "from django.conf import settings; assert settings.DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql'"
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py check
.venv/bin/python manage.py set_admin_code --generate
APP
setfacl -m u:www-data:x /srv/robojudge /srv/robojudge/app
setfacl -R -m u:www-data:rX /srv/robojudge/app/staticfiles
```

Сохраните выведенный восьмизначный код. Он не является паролем Linux-пользователя robojudge. Меняется той же командой; смена завершает старые сеансы входа по коду. Миграции и команды приложения запускайте с загруженным `/etc/robojudge.env`, иначе можно случайно использовать локальную SQLite.

## 5. Служба приложения

```bash
install -m 644 /srv/robojudge/app/deploy/robojudge.service /etc/systemd/system/robojudge.service
systemctl daemon-reload
systemctl enable --now robojudge
curl --retry 10 --retry-connrefused --retry-delay 1 --fail -I -H "Host: $ROBOJUDGE_DOMAIN" http://127.0.0.1:18765/
systemctl status robojudge --no-pager
```

Ожидается HTTP 200. Не запускайте `runserver` на сервере. Приложение работает от отдельного пользователя, не от root.

## 6. Отдельный сайт Nginx и HTTPS

Убедитесь, что файл `/etc/nginx/sites-available/robojudge` ещё не занят существующим сайтом. Шаблон изменяет только конфигурацию нового домена:

```bash
sed "s/rjudge\.robo548\.ru/$ROBOJUDGE_DOMAIN/g" /srv/robojudge/app/deploy/nginx-http.conf > /etc/nginx/sites-available/robojudge
ln -s /etc/nginx/sites-available/robojudge /etc/nginx/sites-enabled/robojudge
nginx -t
systemctl reload nginx
certbot --nginx -d "$ROBOJUDGE_DOMAIN" --redirect
sed -i 's/^DJANGO_SECURE_SSL_REDIRECT=.*/DJANGO_SECURE_SSL_REDIRECT=1/' /etc/robojudge.env
systemctl restart robojudge
certbot renew --dry-run
```

Certbot запросит email и согласие с условиями. Если `nginx -t` завершился ошибкой, исправьте её перед reload. Nginx перечитывает настройки без остановки соседних сайтов. `/media/`, база, секреты и `private_imports/` не должны иметь публичных alias: PDF выдаёт Django, временные ZIP доступны только в сеансе администратора.

```bash
curl --fail -I "https://$ROBOJUDGE_DOMAIN/"
journalctl -u robojudge -n 50 --no-pager
```

Откройте сайт по HTTPS, нажмите «Для админов» внизу и введите цифровой код. Проверьте создание личного и командного соревнования, ввод результатов и публикацию. В «Инструментах» доступны справочник, сводки и ZIP-копии. Пределы резервных копий: 256 МБ ZIP и 512 МБ распакованных данных; отдельный Nginx-location `/tools/` уже включён шаблоном.

## Обновление существующей установки

Сначала создайте полную резервную копию. Если рабочая папка ещё не является Git-репозиторием, используйте [инструкцию перехода существующего сайта](UPGRADE.md): она сохраняет базу, PDF и код входа и заменяет исходники чистым checkout.

Для установки, уже клонированной из JudgeTables:

```bash
bash /srv/robojudge/app/deploy/backup.sh
systemctl stop robojudge
sudo -u robojudge git -C /srv/robojudge/app pull --ff-only
sudo -u robojudge bash <<'APP'
set -e
cd /srv/robojudge/app
set -a
. /etc/robojudge.env
set +a
.venv/bin/python -m pip install -r requirements-lock.txt
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py check
APP
setfacl -R -m u:www-data:rX /srv/robojudge/app/staticfiles
systemctl start robojudge
```

Код доступа повторно не создаётся. Миграция 0013 убирает старые настройки из активной схемы, сохраняя их в `historical_data`, включая пути старых PDF. История миграций остаётся необходимой для обновления существующих баз. ZIP-архивы таблиц версии 1 продолжают импортироваться; новые имеют версию 2.

## Перенос локальных таблиц или старого сайта

Простой путь: на прежней установке скачайте ZIP всех таблиц через «Инструменты», затем загрузите его в «Восстановить ZIP» новой установки. Код доступа и системные аккаунты не переносятся. При совпадении постоянных идентификаторов требуется подтверждение замены. Импортируйте все источники выбранных сводок вместе.

Для побайтового переноса существующего PostgreSQL восстановите его `pg_dump -Fc` и media в отдельной установке, сохраните прежний `/etc/robojudge.env`, затем примените миграции. Не восстанавливайте дамп поверх работающей базы других сайтов. Для SQLite сначала экспортируйте таблицы ZIP; не копируйте `db.sqlite3` в установку, настроенную на PostgreSQL.

## Резервные копии и диагностика

```bash
bash /srv/robojudge/app/deploy/backup.sh
```

Скрипт от root кратко останавливает только RoboJudge для согласованной копии базы и PDF и запускает его обратно даже при ошибке. Сохраняются дамп PostgreSQL, исходники, media, конфигурация и commit ID в `/srv/robojudge/backups/`. Старые копии автоматически не удаляются. Храните копию также вне сервера.

```bash
systemctl status robojudge --no-pager
journalctl -u robojudge -n 100 --no-pager
tail -n 100 /var/log/nginx/robojudge.error.log
```

Для отката остановите только RoboJudge и восстановите согласованные код, базу и media из одной копии. Базу восстанавливайте в отдельную пустую БД через `pg_restore --no-owner --role=robojudge`; переключите `DATABASE_URL` после проверки, верните соответствующую версию кода и запустите службу. Не рассчитывайте на обратные миграции как на замену полной резервной копии.

Справочные материалы: [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/), [Nginx Ubuntu installation](https://ubuntu.com/tutorials/install-and-configure-nginx), [Gunicorn deployment](https://docs.gunicorn.org/en/stable/deploy.html).
