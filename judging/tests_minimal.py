import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .forms import CompetitionForm
from .models import Competition, Criterion, Participant
from .services import add_to_table, publish_results, save_attempt


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class MinimalWorkflowTests(TestCase):
    @override_settings(SITE_NAME='Мой турнир')
    def test_browser_titles_use_configured_site_name(self):
        self.assertContains(self.client.get(reverse('home')), '<title>Мой турнир</title>', html=True)
        response = self.client.get(reverse('competition_detail',args=[self.competition.pk]))
        self.assertContains(response,'<title>Турнир · Мой турнир</title>',html=True)
        self.assertNotContains(response,'RoboJudge')

    def setUp(self):
        self.admin = get_user_model().objects.create_user('administrator', password='Test-2026!', is_staff=True)
        self.visitor = get_user_model().objects.create_user('old-judge', password='Test-2026!')
        self.competition = Competition.objects.create(title='Турнир', date='2026-12-23', created_by=self.admin)
        self.criterion = Criterion.objects.create(competition=self.competition, name='Точное задание')
        self.person = Participant.objects.create(competition=self.competition, full_name='Иванов Иван')
        add_to_table(self.person)

    def test_public_only_has_results_and_footer_login(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'Турнир')
        self.assertContains(response, 'Для админов', count=1)
        self.assertNotContains(response, 'Создать таблицу')
        response = self.client.get(reverse('competition_detail', args=[self.competition.pk]))
        for text in ('Игровое поле', 'Черновики материалов', 'Добавить участника', 'Редактировать'):
            self.assertNotContains(response, text)

    def test_nonadministrator_cannot_edit(self):
        self.client.force_login(self.visitor)
        for name in ('scoreboard', 'competition_edit', 'participant_action', 'publish'):
            args = [self.competition.pk, self.person.pk] if name == 'participant_action' else [self.competition.pk]
            self.assertEqual(self.client.post(reverse(name, args=args), {}).status_code, 403)

    def test_removed_interfaces_are_unavailable(self):
        self.client.force_login(self.admin)
        for path in ('/judges/', f'/competitions/{self.competition.pk}/field/', f'/competitions/{self.competition.pk}/materials/condition/', f'/competitions/{self.competition.pk}/materials/field/preview/'):
            self.assertEqual(self.client.get(path).status_code, 404)
            self.assertEqual(self.client.post(path).status_code, 404)
        self.assertEqual(set(CompetitionForm().fields), {'title', 'date', 'kind', 'regulation', 'summary_maximum'})

    def test_admin_and_csrf(self):
        self.client.force_login(self.admin)
        for name in ('scoreboard', 'competition_edit'):
            self.assertEqual(self.client.get(reverse(name, args=[self.competition.pk])).status_code, 200)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.admin)
        self.assertEqual(csrf.post(reverse('publish', args=[self.competition.pk])).status_code, 403)

    def test_public_snapshot_always_includes_criteria_but_never_draft_scores(self):
        attempt = self.person.attempts.get(number=1)
        payload = {'revision':'0', 'action':'complete', f'score_{self.criterion.pk}':'15.25', 'minutes':'0', 'seconds':'12.50'}
        save_attempt(attempt.pk, self.competition.pk, payload, self.admin)
        publish_results(self.competition.pk)
        save_attempt(attempt.pk, self.competition.pk, {**payload, 'revision':'1', f'score_{self.criterion.pk}':'987.65'}, self.admin)
        response = self.client.get(reverse('competition_detail', args=[self.competition.pk]))
        self.assertContains(response, 'Точное задание')
        self.assertContains(response, '15.25')
        self.assertNotContains(response, '987.65')

    def test_pdf_upload_and_public_access_without_material_publication(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        with override_settings(MEDIA_ROOT=directory):
            self.client.force_login(self.admin)
            self.competition.criteria_locked = True
            self.competition.save()
            response = self.client.post(reverse('competition_edit', args=[self.competition.pk]), {
                'title':'Турнир', 'date':'2026-12-23',
                'regulation':SimpleUploadedFile('rules.pdf', b'%PDF-1.4\nRegulation'),
                'field_pdf':SimpleUploadedFile('field.pdf', b'%PDF-1.4\nField'),
                'judges':[self.visitor.pk],
            })
            self.assertEqual(response.status_code, 302)
            self.competition.refresh_from_db()
            self.assertNotIn('field_pdf', {f.name for f in self.competition._meta.fields})
            self.client.logout()
            response = self.client.get(reverse('regulation', args=[self.competition.pk]))
            self.assertEqual(b''.join(response.streaming_content), b'%PDF-1.4\nRegulation')
