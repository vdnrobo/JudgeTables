
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Competition, Participant


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ManualEntryTests(TestCase):
    def setUp(self):
        self.organizer = get_user_model().objects.create_user('org', password='Strong-Test-2026!', is_staff=True)
        self.administrator = get_user_model().objects.create_user('judge', password='Strong-Test-2026!', is_staff=True)
        self.competition = Competition.objects.create(title='Уже прошло', date='2020-01-01', created_by=self.organizer)

    def test_administrator_adds_participant(self):
        self.client.force_login(self.administrator)
        response = self.client.post(reverse('scoreboard', args=[self.competition.pk]), {
            'action': 'manual', 'manual-last_name': 'Иванов', 'manual-first_name': 'Иван', 'manual-organization': '548'})
        self.assertEqual(response.status_code, 302)
        participant = self.competition.participants.get()
        self.assertEqual(participant.full_name, 'Иванов Иван')
        self.assertEqual(participant.historical_data, {})
        self.assertTrue(participant.in_table)
        self.assertEqual(participant.attempts.count(), 2)

    def test_account_and_registration_endpoints_are_gone(self):
        for path in ('/signup/', '/account/', '/account/profile/', f'/competitions/{self.competition.pk}/register/', f'/competitions/{self.competition.pk}/participants/1/confirm-result/'):
            for action in (self.client.get, self.client.post):
                self.assertEqual(action(path).status_code, 404)
        response = self.client.get(reverse('home'))
        for text in ('Личный кабинет', 'Регистрация', 'Подать заявку'):
            self.assertNotContains(response, text)

    def test_new_competition_has_manual_form_and_staff_login(self):
        self.client.force_login(self.administrator)
        response = self.client.get(reverse('scoreboard', args=[self.competition.pk]))
        self.assertContains(response, 'name="manual-last_name"')
        self.assertNotContains(response, 'name="manual-contact"')
        self.client.logout()
        self.assertContains(self.client.get(reverse('login')), 'name="code"')


    def test_duplicate_requires_confirmation_bound_to_name_and_matches(self):
        self.client.force_login(self.administrator)
        url = reverse('scoreboard', args=[self.competition.pk])
        person = Participant.objects.create(competition=self.competition, full_name='ИВАНОВ  Семён', in_table=True)
        data = {'action': 'manual', 'manual-last_name': 'иванов', 'manual-first_name': 'семен', 'manual-organization': 'Другая'}
        response = self.client.post(url, data)
        self.assertContains(response, 'уже есть в таблице.')
        self.assertEqual(self.competition.participants.count(), 1)
        token = response.context['duplicate_token']
        # A guessed confirmation cannot bypass the warning.
        self.client.post(url, {**data, 'confirm_duplicate': 'yes'})
        self.assertEqual(self.competition.participants.count(), 1)
        # Changing the form after the warning requires confirmation again.
        self.client.post(url, {**data, 'manual-first_name': 'Семен', 'confirm_duplicate': token})
        self.assertEqual(self.competition.participants.count(), 1)
        # Another judge adding a namesake also invalidates the old confirmation.
        other = Participant.objects.create(competition=self.competition, full_name='Иванов Семен', in_table=True)
        response = self.client.post(url, {**data, 'confirm_duplicate': token})
        self.assertEqual(self.competition.participants.count(), 2)
        token = response.context['duplicate_token']
        response = self.client.post(url, {**data, 'confirm_duplicate': token})
        created = self.competition.participants.exclude(pk__in=[person.pk, other.pk]).get()
        self.assertRedirects(response, f'{url}#participant-{created.pk}')
        self.assertEqual(created.attempts.count(), 2)

    def test_duplicates_are_only_checked_in_this_competition_table(self):
        self.client.force_login(self.administrator)
        Participant.objects.create(competition=self.competition, full_name='Иванов Иван', in_table=False)
        other = Competition.objects.create(title='Другое', date='2020-01-01', created_by=self.organizer)
        Participant.objects.create(competition=other, full_name='Иванов Иван', in_table=True)
        url = reverse('scoreboard', args=[self.competition.pk])
        response = self.client.post(url, {'action': 'manual', 'manual-last_name': 'Иванов', 'manual-first_name': 'Иван'})
        created = self.competition.participants.get(in_table=True)
        self.assertRedirects(response, f'{url}#participant-{created.pk}')

    def test_delete_requires_confirmation_and_preserves_public_snapshot(self):
        from .services import add_to_table
        person = Participant.objects.create(competition=self.competition, full_name='Удаляемый Участник')
        add_to_table(person)
        snapshot = [{'participant_id': person.pk, 'full_name': person.full_name, 'total': '15'}]
        self.competition.published_results = snapshot
        self.competition.save()
        self.client.force_login(self.administrator)
        url = reverse('participant_delete', args=[self.competition.pk, person.pk])
        self.assertContains(self.client.get(url), 'Удалить Удаляемый Участник?')
        self.assertTrue(Participant.objects.filter(pk=person.pk).exists())
        self.assertEqual(self.client.post(url).status_code, 400)
        self.assertRedirects(self.client.post(url, {'confirm_delete': 'yes'}), reverse('scoreboard', args=[self.competition.pk]))
        self.assertFalse(Participant.objects.filter(pk=person.pk).exists())
        self.assertFalse(self.competition.participants.filter(attempts__isnull=False).exists())
        self.competition.refresh_from_db()
        self.assertEqual(self.competition.published_results, snapshot)
