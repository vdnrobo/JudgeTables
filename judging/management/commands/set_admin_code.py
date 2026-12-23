import getpass
import re
import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from judging.models import AdministratorAccess


class Command(BaseCommand):
    help = 'Задать код администратора (8–12 цифр) или сгенерировать новый.'

    def add_arguments(self, parser):
        parser.add_argument('--generate', action='store_true')

    @transaction.atomic
    def handle(self, *args, **options):
        if options['generate']:
            code = ''.join(str(secrets.randbelow(10)) for _ in range(8))
        else:
            code = getpass.getpass('Новый код (8–12 цифр): ')
            if code != getpass.getpass('Повторите код: '):
                raise CommandError('Коды не совпадают.')
        if not re.fullmatch(r'[0-9]{8,12}', code):
            raise CommandError('Нужен код из 8–12 цифр.')
        User = get_user_model()
        access = AdministratorAccess.objects.select_for_update().filter(pk=1).first()
        if access:
            user = User.objects.select_for_update().get(pk=access.user_id)
        else:
            user = User(username='robojudge-code-'+secrets.token_hex(6), is_staff=True)
        user.is_active = True
        user.is_staff = True
        user.set_unusable_password()  # A code change invalidates existing code-login sessions.
        user.save()
        AdministratorAccess.objects.update_or_create(pk=1, defaults={
            'user':user, 'code_hash':make_password(code),
            'failures':0, 'first_failure':None, 'locked_until':None,
        })
        self.stdout.write('Код обновлён. Старые сеансы входа по коду завершены.')
        if options['generate']:
            self.stdout.write(f'Код администратора: {code}')
