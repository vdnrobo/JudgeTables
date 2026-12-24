from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from .forms import CompetitionForm
from .models import Competition, Criterion, Participant
from .services import add_to_table, save_attempt, ranking, publish_results
from .archives import export_archive, read_archive, restore_archive, backup_fingerprint


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ThresholdAwardsTests(TestCase):
    def setUp(self):
        self.admin=get_user_model().objects.create_user('threshold-admin',is_staff=True)
        self.comp=Competition.objects.create(title='Пороги',date='2026-12-24',created_by=self.admin,prize_threshold=Decimal('60'),winner_threshold=Decimal('90'))
        self.reward=Criterion.objects.create(competition=self.comp,name='Задание')
        self.penalty=Criterion.objects.create(competition=self.comp,name='Штраф',kind='penalty')
        self.entry=Participant.objects.create(competition=self.comp,full_name='Иванов Иван')
        add_to_table(self.entry)

    def complete(self,value,penalty='0',number=1,action='complete'):
        attempt=self.entry.attempts.get(number=number)
        save_attempt(attempt.pk,self.comp.pk,{'revision':str(attempt.revision),'action':action,f'score_{self.reward.pk}':value,f'score_{self.penalty.pk}':penalty,'minutes':'0','seconds':'1'},self.admin)

    def test_inclusive_thresholds_and_whole_best_attempt_with_penalties(self):
        for value,expected in [('59.99','participant'),('60','prizewinner'),('89.99','prizewinner'),('90','winner')]:
            self.complete(value)
            self.assertEqual(ranking(self.comp)[0]['award_status'],expected)
        self.complete('100','15')
        self.assertEqual(ranking(self.comp)[0]['award_status'],'prizewinner')
        self.complete('90',number=2)
        self.assertEqual(ranking(self.comp)[0]['award_status'],'winner')

    def test_empty_draft_zero_and_unset_thresholds(self):
        self.comp.prize_threshold=Decimal('0'); self.comp.winner_threshold=None
        self.assertEqual(ranking(self.comp)[0]['award_status'],'participant')
        self.complete('100',action='draft')
        self.assertEqual(ranking(self.comp)[0]['award_status'],'participant')
        self.complete('0')
        self.assertEqual(ranking(self.comp)[0]['award_status'],'prizewinner')
        self.comp.prize_threshold=None
        self.assertEqual(ranking(self.comp)[0]['award_status'],'participant')

    def test_validation_and_public_snapshot_isolation(self):
        for value in ('59','60'):
            form=CompetitionForm({'title':'Пороги','date':'2026-12-24','prize_threshold':'60','winner_threshold':value},instance=self.comp)
            self.assertFalse(form.is_valid())
            self.assertIn('winner_threshold',form.errors)
        self.complete('70'); publish_results(self.comp.pk); self.comp.refresh_from_db()
        self.assertEqual(self.comp.published_results[0]['award_status'],'prizewinner')
        self.comp.winner_threshold=Decimal('65'); self.comp.save()
        self.assertEqual(ranking(self.comp)[0]['award_status'],'winner')
        self.comp.refresh_from_db()
        self.assertEqual(self.comp.published_results[0]['award_status'],'prizewinner')
        publish_results(self.comp.pk); self.comp.refresh_from_db()
        self.assertEqual(self.comp.published_results[0]['award_status'],'winner')

    def test_backup_preserves_thresholds_and_manual_endpoint_is_gone(self):
        stream=export_archive([self.comp.pk]); data=read_archive(stream)
        self.comp.prize_threshold=Decimal('10'); self.comp.save()
        restore_archive(stream,data,[str(self.comp.backup_id)],self.admin,backup_fingerprint([str(self.comp.backup_id)]),True)
        self.comp.refresh_from_db()
        self.assertEqual(self.comp.prize_threshold,Decimal('60'))
        stream.close()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(f'/competitions/{self.comp.pk}/participants/{self.entry.pk}/',{'action':'award','award_status':'winner'}).status_code,404)
