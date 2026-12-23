import shutil
import tempfile
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .forms import CompetitionForm
from .models import Attempt, Competition, Criterion, Participant, validate_pdf
from .services import ConflictError, add_to_table, format_time, publish_results, ranking, save_attempt


class JudgingTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.organizer = User.objects.create_user('organizer', password='TestPass!2026', is_staff=True)
        self.administrator = User.objects.create_user('judge', password='TestPass!2026', is_staff=True)
        self.outsider = User.objects.create_user('outsider', password='TestPass!2026')
        self.competition = Competition.objects.create(title='Робот на трассе', date='2026-10-10', created_by=self.organizer)
        self.reward = Criterion.objects.create(competition=self.competition, name='Точность', kind='reward')
        self.penalty = Criterion.objects.create(competition=self.competition, name='Касания', kind='penalty', order=1)
        self.participant = Participant.objects.create(competition=self.competition, full_name='Иван Иванов', historical_data={'organization':'Робоклуб','contact':'private@example.com','status':'accepted'})
        add_to_table(self.participant)
        self.first = self.participant.attempts.get(number=1)
        self.second = self.participant.attempts.get(number=2)

    def payload(self, reward='10.25', penalty='2.10', seconds='5.12', action='complete', revision=0):
        return {'revision': str(revision), 'action': action, f'score_{self.reward.pk}': reward,
                f'score_{self.penalty.pk}': penalty, 'minutes': '1', 'seconds': seconds}

    def save(self, attempt, **kwargs):
        save_attempt(attempt.pk, self.competition.pk, self.payload(**kwargs), self.administrator)
        attempt.refresh_from_db()

    def test_decimal_penalties_and_negative_total(self):
        self.save(self.first, reward='1,25', penalty='3.10')
        self.assertEqual(self.first.total([self.reward, self.penalty]), Decimal('-1.85'))
        self.assertEqual(self.first.duration_cs, 6512)
        self.assertEqual(format_time(self.first.duration_cs), '1:05.12')

    def test_published_matrix_uses_whole_best_attempt_and_snapshot_order(self):
        self.reward.name = 'Я первый критерий'
        self.reward.save()
        self.penalty.name = 'А второй критерий'
        self.penalty.save()
        self.save(self.first, reward='12', penalty='2', seconds='20')
        self.save(self.second, reward='15', penalty='5', seconds='10')
        waiting = Participant.objects.create(competition=self.competition, full_name='Без попытки')
        add_to_table(waiting)
        publish_results(self.competition.pk)
        self.save(self.second, reward='99', penalty='0', revision=1)
        response = self.client.get(reverse('competition_detail', args=[self.competition.pk]))
        matrix = response.context['result_matrix']
        self.assertEqual([row['name'] for row in matrix['rows']], ['Я первый критерий', 'А второй критерий'])
        self.assertEqual([row['cells'][0]['value'] for row in matrix['rows']], ['15', '5'])
        self.assertEqual([row['cells'][1] for row in matrix['rows']], [None, None])
        self.assertEqual(matrix['columns'][0]['total'], '10')
        self.assertContains(response, 'data-result-search')
        self.assertNotContains(response, 'private@example.com')


    def test_best_whole_attempt_points_then_time(self):
        self.save(self.first, reward='12', penalty='2', seconds='20')
        self.save(self.second, reward='15', penalty='5', seconds='10')
        row = ranking(self.competition)[0]
        self.assertEqual(row['best'].pk, self.second.pk)
        self.assertEqual(row['total'], Decimal('10'))
        self.save(self.first, reward='13', penalty='2', seconds='40', revision=1)
        self.assertEqual(ranking(self.competition)[0]['best'].pk, self.first.pk)

    def test_draft_incomplete_not_ranked_and_empty_not_zero(self):
        self.save(self.first, reward='', penalty='', action='draft')
        self.assertEqual(self.first.values, {})
        self.assertIsNone(ranking(self.competition)[0]['rank'])
        with self.assertRaises(ValidationError):
            self.save(self.first, reward='', revision=1)
        self.first.refresh_from_db()
        self.assertEqual(self.first.revision, 1)

    def test_draft_can_omit_time(self):
        payload = self.payload(action='draft')
        payload.update(minutes='', seconds='')
        save_attempt(self.first.pk, self.competition.pk, payload, self.administrator)
        self.first.refresh_from_db()
        self.assertIsNone(self.first.duration_cs)

    def test_zero_is_valid(self):
        self.save(self.first, reward='0', penalty='0', seconds='0')
        self.assertTrue(self.first.completed)
        self.assertEqual(self.first.total([self.reward, self.penalty]), Decimal(0))

    def test_ties_use_competition_ranking(self):
        self.save(self.first, reward='10', penalty='0')
        for name, reward in [('Пётр Петров', '10'), ('Сергей Сергеев', '9')]:
            p = Participant.objects.create(competition=self.competition, full_name=name)
            add_to_table(p)
            self.save(p.attempts.get(number=1), reward=reward, penalty='0')
        self.assertEqual([row['rank'] for row in ranking(self.competition)], [1, 1, 3])

    def test_invalid_scores_and_time(self):
        for value in ['-1', 'NaN', 'Infinity', '2.123', '<script>', '999999999999999999999999']:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.save(self.first, reward=value)
        for seconds in ['60', '-1', '1.001', 'NaN']:
            with self.subTest(seconds=seconds), self.assertRaises(ValidationError):
                self.save(self.first, seconds=seconds)
        for minutes, seconds in [('', '1'), ('1', ''), ('-1', '1'), ('1.1', '1'), ('1000000', '1')]:
            payload = self.payload()
            payload.update(minutes=minutes, seconds=seconds)
            with self.assertRaises(ValidationError):
                save_attempt(self.first.pk, self.competition.pk, payload, self.administrator)

    def test_conflict_rejects_stale_revision(self):
        self.save(self.first)
        with self.assertRaises(ConflictError):
            self.save(self.first, reward='99', revision=0)
        self.first.refresh_from_db()
        self.assertEqual(self.first.values[str(self.reward.pk)], '10.25')

    def test_publication_snapshot_excludes_contacts_and_drafts(self):
        self.save(self.first)
        self.save(self.second, reward='100', action='draft')
        publish_results(self.competition.pk)
        self.competition.refresh_from_db()
        snapshot = self.competition.published_results
        self.assertEqual(snapshot[0]['total'], '8.15')
        self.assertEqual(snapshot[0]['attempts'][1]['scores'], [])
        self.assertNotIn('private@example.com', str(snapshot))
        self.save(self.first, reward='20', revision=1)
        self.competition.refresh_from_db()
        self.assertEqual(self.competition.published_results, snapshot)
        response = self.client.get(reverse('competition_detail', args=[self.competition.pk]))
        self.assertContains(response, '8.15')
        self.assertNotContains(response, 'private@example.com')
        self.assertNotContains(response, '100.00')
        publish_results(self.competition.pk)
        self.competition.refresh_from_db()
        self.assertEqual(self.competition.published_results[0]['total'], '17.90')

    def test_attempt_data_survives_requery_and_new_session(self):
        self.save(self.first)
        fresh = Attempt.objects.get(pk=self.first.pk)
        self.assertTrue(fresh.completed)
        self.assertEqual(fresh.values[str(self.reward.pk)], '10.25')
        client = Client()
        client.force_login(self.administrator)
        self.assertContains(client.get(reverse('scoreboard', args=[self.competition.pk])), '10.25')

    def test_select_existing_participant_without_approval(self):
        p = Participant.objects.create(competition=self.competition, full_name='Участник Иван')
        self.client.force_login(self.administrator)
        response = self.client.post(reverse('scoreboard', args=[self.competition.pk]), {'action': 'select', 'participant': p.pk})
        self.assertEqual(response.status_code, 302)
        p.refresh_from_db()
        self.assertTrue(p.in_table)
        self.assertEqual(p.attempts.count(), 2)

    def test_public_registration_is_removed(self):
        self.assertEqual(self.client.post(f'/competitions/{self.competition.pk}/register/').status_code, 404)

    def test_manual_add_and_duplicate_select(self):
        self.client.force_login(self.administrator)
        response = self.client.post(reverse('scoreboard', args=[self.competition.pk]), {
            'action': 'manual', 'manual-last_name': 'Ручной', 'manual-first_name': 'участник', 'manual-organization': 'Клуб', 'manual-contact': 'phone'})
        self.assertEqual(response.status_code, 302)
        p = Participant.objects.get(full_name='Ручной участник')
        self.assertTrue(p.in_table)
        add_to_table(p)
        self.assertEqual(p.attempts.count(), 2)

    def test_empty_participant_selection_reports_error(self):
        self.client.force_login(self.administrator)
        for value in ['', 'invalid']:
            response = self.client.post(reverse('scoreboard', args=[self.competition.pk]), {'action': 'select', 'participant': value})
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'Выберите участника из списка.')


    def test_csrf_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.administrator)
        response = client.post(reverse('attempt_save', args=[self.competition.pk, self.first.pk]), self.payload())
        self.assertEqual(response.status_code, 403)

    def test_score_endpoint_validation_and_conflict(self):
        self.client.force_login(self.administrator)
        url = reverse('attempt_save', args=[self.competition.pk, self.first.pk])
        self.assertEqual(self.client.post(url, self.payload(reward='-1')).status_code, 400)
        self.assertEqual(self.client.post(url, self.payload()).status_code, 200)
        self.assertEqual(self.client.post(url, self.payload()).status_code, 409)

    def competition_payload(self):
        return {'title': 'Новый старт', 'date': '2026-11-12', 'description': 'Описание', 'registration_open': 'on',
            'judges': [self.administrator.pk], 'criteria-TOTAL_FORMS': '2', 'criteria-INITIAL_FORMS': '0',
            'criteria-MIN_NUM_FORMS': '1', 'criteria-MAX_NUM_FORMS': '40',
            'criteria-0-name': 'Баллы', 'criteria-0-kind': 'reward', 'criteria-0-order': '0',
            'criteria-1-name': 'Штраф', 'criteria-1-kind': 'penalty', 'criteria-1-order': '1'}


    def test_at_least_one_criterion_required(self):
        self.client.force_login(self.organizer)
        payload = self.competition_payload()
        payload['criteria-TOTAL_FORMS'] = '0'
        response = self.client.post(reverse('competition_create'), payload)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Competition.objects.filter(title='Новый старт').exists())

    def test_criteria_locked_after_first_save_even_with_forged_post(self):
        self.save(self.first, action='draft')
        self.client.force_login(self.organizer)
        payload = self.competition_payload()
        payload['criteria-INITIAL_FORMS'] = '2'
        payload['criteria-0-id'] = str(self.reward.pk)
        payload['criteria-0-kind'] = 'penalty'
        payload['criteria-0-DELETE'] = 'on'
        response = self.client.post(reverse('competition_edit', args=[self.competition.pk]), payload)
        self.assertEqual(response.status_code, 302)
        self.reward.refresh_from_db()
        self.assertEqual(self.reward.kind, 'reward')
        self.assertEqual(self.competition.criteria.count(), 2)


    def test_pdf_validation(self):
        valid = SimpleUploadedFile('rules.PDF', b'%PDF-1.4\n%%EOF', content_type='application/pdf')
        validate_pdf(valid)
        self.assertEqual(valid.tell(), 0)
        for name, content in [('rules.txt', b'%PDF-1.4'), ('rules.pdf', b'fake pdf')]:
            with self.subTest(name=name), self.assertRaises(ValidationError):
                validate_pdf(SimpleUploadedFile(name, content))
        oversized = SimpleUploadedFile('big.pdf', b'%PDF-1.4')
        oversized.size = 20 * 1024 * 1024 + 1
        with self.assertRaises(ValidationError):
            validate_pdf(oversized)

    def test_pdf_upload_replacement_and_download(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        with override_settings(MEDIA_ROOT=directory):
            payload = {'title': self.competition.title, 'date': '2026-10-10'}
            for content in [b'%PDF-1.4\nfirst', b'%PDF-1.4\nsecond']:
                form = CompetitionForm(payload, {'regulation': SimpleUploadedFile('rules.pdf', content)}, instance=self.competition)
                self.assertTrue(form.is_valid(), form.errors)
                form.save()
                response = self.client.get(reverse('regulation', args=[self.competition.pk]))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(b''.join(response.streaming_content), content)

    def test_no_regulation_is_404(self):
        self.assertEqual(self.client.get(reverse('regulation', args=[self.competition.pk])).status_code, 404)

    def configure_repeats(self, criterion=None, points='15', limit=2):
        criterion = criterion or self.reward
        criterion.points_per_repeat = Decimal(points)
        criterion.repeat_limit = limit
        criterion.full_clean()
        criterion.save()

    def test_repeated_criterion_whole_completions(self):
        self.configure_repeats()
        for revision, value in enumerate(['0', '15', '30']):
            self.save(self.first, reward=value, penalty='0', revision=revision)
            self.assertEqual(self.first.values[str(self.reward.pk)], value)
            self.assertEqual(self.first.partial_criteria, [])

    def test_repeated_criterion_accepts_direct_partial_scores(self):
        self.configure_repeats()
        for revision, value in enumerate(['1', '14.99', '22.5', '29.99']):
            with self.subTest(value=value):
                self.save(self.first, reward=value, revision=revision)
                self.assertEqual(self.first.values[str(self.reward.pk)], value)
                self.assertEqual(self.first.partial_criteria, [str(self.reward.pk)])

    def test_partial_credit_persists_and_publishes(self):
        self.configure_repeats()
        payload = self.payload(reward='22,50', penalty='0')
        save_attempt(self.first.pk, self.competition.pk, payload, self.administrator)
        self.first.refresh_from_db()
        self.assertEqual(self.first.partial_criteria, [str(self.reward.pk)])
        self.assertEqual(self.first.total([self.reward, self.penalty]), Decimal('22.50'))
        self.client.force_login(self.administrator)
        response = self.client.get(reverse('scoreboard', args=[self.competition.pk]))
        self.assertNotContains(response, 'data-partial-toggle')
        self.assertNotContains(response, 'data-repeat-count')
        publish_results(self.competition.pk)
        self.competition.refresh_from_db()
        self.assertTrue(self.competition.published_results[0]['attempts'][0]['scores'][0]['partial'])
        self.assertContains(self.client.get(reverse('competition_detail', args=[self.competition.pk])), 'частичный зачёт')
        self.save(self.first, reward='30', penalty='0', revision=1)
        self.assertEqual(self.first.partial_criteria, [])
        self.competition.refresh_from_db()
        self.assertTrue(self.competition.published_results[0]['attempts'][0]['scores'][0]['partial'])

    def test_repeated_maximum_also_applies_to_partial_and_drafts(self):
        self.configure_repeats()
        for action in ['complete', 'draft']:
            for partial in [False, True]:
                payload = self.payload(reward='30.01', action=action)
                if partial:
                    payload[f'partial_{self.reward.pk}'] = 'on'
                with self.subTest(action=action, partial=partial), self.assertRaises(ValidationError):
                    save_attempt(self.first.pk, self.competition.pk, payload, self.administrator)

    def test_decimal_repeat_unit_and_repeated_penalties(self):
        self.configure_repeats(self.reward, '0.15', 3)
        self.configure_repeats(self.penalty, '0.05', 4)
        self.save(self.first, reward='0.45', penalty='0.20')
        self.assertEqual(self.first.total([self.reward, self.penalty]), Decimal('0.25'))

    def test_repeat_configuration_requires_both_positive_fields(self):
        for points, limit in [(Decimal('15'), None), (None, 2), (Decimal(0), 2), (Decimal('15'), 0), (Decimal('-1'), 2), (Decimal('999999999.99'), 2)]:
            self.reward.points_per_repeat = points
            self.reward.repeat_limit = limit
            with self.subTest(points=points, limit=limit), self.assertRaises(ValidationError):
                self.reward.full_clean()

    def test_create_repeated_criterion_through_form(self):
        self.client.force_login(self.organizer)
        payload = self.competition_payload()
        payload.update({'criteria-0-points_per_repeat': '15', 'criteria-0-repeat_limit': '2'})
        response = self.client.post(reverse('competition_create'), payload)
        self.assertEqual(response.status_code, 302)
        c = Competition.objects.get(title='Новый старт').criteria.get(kind='reward')
        self.assertEqual(c.maximum_score, Decimal('30'))
        payload['title'] = 'Неполная настройка'
        payload['criteria-0-repeat_limit'] = ''
        self.assertEqual(self.client.post(reverse('competition_create'), payload).status_code, 200)
        self.assertFalse(Competition.objects.filter(title='Неполная настройка').exists())

    def test_repeat_config_frozen_after_scoring(self):
        self.configure_repeats()
        self.save(self.first, reward='15')
        self.client.force_login(self.organizer)
        payload = self.competition_payload()
        payload.update({'criteria-INITIAL_FORMS': '2', 'criteria-0-id': str(self.reward.pk),
                        'criteria-0-points_per_repeat': '99', 'criteria-0-repeat_limit': '9'})
        self.assertEqual(self.client.post(reverse('competition_edit', args=[self.competition.pk]), payload).status_code, 302)
        self.reward.refresh_from_db()
        self.assertEqual(self.reward.maximum_score, Decimal('30'))

    def test_matrix_final_uses_one_best_attempt(self):
        self.save(self.first, reward='10', penalty='0')
        self.save(self.second, reward='15', penalty='10')
        self.client.force_login(self.administrator)
        response = self.client.get(reverse('scoreboard', args=[self.competition.pk]))
        rows = response.context['rows'][0]['criteria_rows']
        self.assertEqual([r['final'] for r in rows], ['10', '0'])
        self.assertEqual([r['final_display'] for r in rows], [Decimal('10'), Decimal('0')])
        self.assertEqual([len(r['cells']) for r in rows], [2, 2])
        self.assertContains(response, 'data-final-score')
        self.assertContains(response, 'Из попытки 1')

    def test_bounded_criterion_allows_partial_but_not_over_maximum(self):
        self.reward.score_limit = Decimal('15')
        self.reward.save()
        self.save(self.first, reward='12.5', penalty='0')
        with self.assertRaises(ValidationError):
            self.save(self.second, reward='15.01')

    def test_criterion_editor_mode_and_maximum(self):
        self.client.force_login(self.organizer)
        payload = self.competition_payload()
        payload.update({'criteria-0-scoring_mode': 'bounded', 'criteria-0-score_limit': '15', 'criteria-1-scoring_mode': 'free'})
        self.assertEqual(self.client.post(reverse('competition_create'), payload).status_code, 302)
        c = Competition.objects.get(title='Новый старт').criteria.get(kind='reward')
        self.assertEqual(c.maximum_score, Decimal('15'))
        payload.update({'title': 'Нет максимума', 'criteria-0-score_limit': ''})
        self.assertEqual(self.client.post(reverse('competition_create'), payload).status_code, 200)
        self.assertFalse(Competition.objects.filter(title='Нет максимума').exists())

    def test_criteria_follow_insertion_order_despite_legacy_order_values(self):
        self.reward.order = 30
        self.reward.save()
        self.penalty.order = 5
        self.penalty.save()
        third = Criterion.objects.create(competition=self.competition, name='Абсолютно первый по алфавиту', order=0)
        expected = [self.reward.pk, self.penalty.pk, third.pk]
        self.assertEqual(list(self.competition.criteria.values_list('pk', flat=True)), expected)
        self.client.force_login(self.administrator)
        response = self.client.get(reverse('scoreboard', args=[self.competition.pk]))
        self.assertEqual([r['criterion'].pk for r in response.context['rows'][0]['criteria_rows']], expected)


    def test_delete_removes_competition_results_but_keeps_users(self):
        self.save(self.first)
        publish_results(self.competition.pk)
        self.client.force_login(self.organizer)
        response = self.client.post(reverse('competition_delete', args=[self.competition.pk]))
        self.assertRedirects(response, reverse('home'))
        self.assertFalse(Competition.objects.filter(pk=self.competition.pk).exists())
        self.assertFalse(Participant.objects.filter(pk=self.participant.pk).exists())
        self.assertFalse(Attempt.objects.filter(pk=self.first.pk).exists())
        self.assertFalse(Criterion.objects.filter(pk=self.reward.pk).exists())
        self.assertTrue(get_user_model().objects.filter(pk=self.administrator.pk).exists())


    def test_delete_removes_current_pdf_after_commit(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        with override_settings(MEDIA_ROOT=directory):
            self.competition.regulation.save('rules.pdf', SimpleUploadedFile('rules.pdf', b'%PDF-1.4'))
            storage, name = self.competition.regulation.storage, self.competition.regulation.name
            self.client.force_login(self.organizer)
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse('competition_delete', args=[self.competition.pk]))
            self.assertFalse(storage.exists(name))
