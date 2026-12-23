from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from .models import AdministratorAccess


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class CodeLoginTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('code-admin', is_staff=True)
        self.access = AdministratorAccess.objects.create(user=self.user, code_hash=make_password('01234567'))

    def test_code_only_login_preserves_leading_zero_and_safe_redirect(self):
        response = self.client.get('/login/')
        self.assertContains(response, 'name="code"')
        self.assertNotContains(response, 'name="username"')
        self.assertNotContains(response, 'name="password"')
        self.assertRedirects(self.client.post('/login/', {'code':'01234567','next':'https://evil.example/'}), '/')
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)
        self.assertContains(self.client.get('/'), 'Создать таблицу')

    def test_five_failures_lock_across_clients_and_restart_until_expiry(self):
        for index in range(5):
            response = Client().post('/login/', {'code':'99999999'})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(self.client.post('/login/', {'code':'01234567'}).status_code, 429)
        self.assertNotIn('_auth_user_id', self.client.session)
        AdministratorAccess.objects.filter(pk=1).update(locked_until=timezone.now()-timedelta(seconds=1), first_failure=timezone.now()-timedelta(minutes=16))
        self.assertRedirects(self.client.post('/login/', {'code':'01234567'}), '/')

    def test_invalid_input_and_disabled_administrator_do_not_login(self):
        for code in ('', '1234', 'abcdefgh'):
            self.client.post('/login/', {'code':code})
            self.assertNotIn('_auth_user_id', self.client.session)
        self.user.is_active = False
        self.user.save()
        self.client.post('/login/', {'code':'01234567'})
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_csrf_required_and_old_password_interfaces_gone(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post('/login/', {'code':'01234567'}).status_code, 403)
        for path in ('/admin/', '/admin/login/', '/password/change/'):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_command_hashes_code_and_invalidates_previous_sessions(self):
        self.client.post('/login/', {'code':'01234567'})
        with patch('getpass.getpass', side_effect=['87654321', '87654321']):
            call_command('set_admin_code', stdout=StringIO())
        self.access.refresh_from_db()
        self.assertNotEqual(self.access.code_hash, '87654321')
        self.assertNotContains(self.client.get('/'), 'Создать таблицу')
        self.assertRedirects(self.client.post('/login/', {'code':'87654321'}), '/')
