import io
import json
import shutil
import tempfile
from decimal import Decimal
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .archives import export_archive, read_archive, restore_archive, backup_fingerprint
from .directory import merge_people
from .models import Competition, Criterion, Participant, Person, Team, Summary
from .services import add_to_table, save_attempt, publish_results
from .summaries import build_summary, publish_summary


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class AdminToolsTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user('tools-admin',is_staff=True)
        self.person = Person.objects.create(full_name='Иванов Иван')
        self.client.force_login(self.admin)
        self.directory = tempfile.mkdtemp()
        self.media = override_settings(MEDIA_ROOT=self.directory)
        self.media.enable()
        self.addCleanup(self.media.disable)
        self.addCleanup(shutil.rmtree,self.directory)

    def competition(self,title='Турнир',maximum='100',kind='individual'):
        comp = Competition.objects.create(title=title,date='2026-12-23',created_by=self.admin,kind=kind)
        Criterion.objects.create(competition=comp,name='Задание',score_limit=Decimal(maximum) if maximum else None)
        return comp

    def entry(self,comp,person=None,value='100',team=None):
        person = person or self.person
        entry = Participant.objects.create(competition=comp,full_name=team.name if team else person.full_name,person=None if team else person,team=team,roster=[{'id':str(p.pk),'name':p.full_name} for p in team.members.all()] if team else [])
        add_to_table(entry)
        if value is not None:
            save_attempt(entry.attempts.get(number=1).pk,comp.pk,{'revision':'0','action':'complete',f'score_{comp.criteria.get().pk}':value,'minutes':'0','seconds':'10'},self.admin)
        return entry

    def test_average_percentage_then_coverage_and_missing_excluded(self):
        one = self.competition('Один','30')
        two = self.competition('Два')
        three = self.competition('Три')
        single = Person.objects.create(full_name='Полный Один')
        lower = Person.objects.create(full_name='Девяносто Все')
        for comp in (one,two,three):
            maximum = comp.criteria.get().score_limit
            self.entry(comp,value=str(maximum))
            self.entry(comp,lower,str(maximum*Decimal('.9')))
            if comp==one:
                self.entry(comp,single,str(maximum))
            publish_results(comp.pk)
        summary = Summary.objects.create(title='Общая')
        summary.competitions.set([one,two,three])
        rows = build_summary(summary)['rows']
        self.assertEqual([r['person_uuid'] for r in rows],[str(self.person.pk),str(single.pk),str(lower.pk)])
        self.assertEqual([r['average'] for r in rows],['100.00','100.00','90.00'])
        self.assertEqual([r['count'] for r in rows],[3,1,3])

    def test_team_score_counts_for_every_frozen_member_and_publication_isolated(self):
        second = Person.objects.create(full_name='Петров Пётр')
        team = Team.objects.create(name='Роботы')
        team.members.set([self.person,second])
        comp = self.competition(kind='team')
        entry = self.entry(comp,value='100',team=team)
        publish_results(comp.pk)
        team.members.clear()
        summary = Summary.objects.create(title='Команды и люди')
        summary.competitions.add(comp)
        publish_summary(summary.pk)
        summary.refresh_from_db()
        old = summary.published_data
        self.assertEqual({r['person_uuid'] for r in old['rows']},{str(self.person.pk),str(second.pk)})
        self.assertEqual({r['rank'] for r in old['rows']},{1})
        attempt = entry.attempts.get(number=1)
        save_attempt(attempt.pk,comp.pk,{'revision':'1','action':'complete',f'score_{comp.criteria.get().pk}':'50','minutes':'0','seconds':'10'},self.admin)
        publish_results(comp.pk)
        summary.refresh_from_db()
        self.assertEqual(summary.published_data,old)
        publish_summary(summary.pk)
        summary.refresh_from_db()
        self.assertEqual({r['average'] for r in summary.published_data['rows']},{'50.00'})

    def test_unbounded_requires_explicit_maximum_and_only_published_results_count(self):
        comp = self.competition(maximum=None)
        self.entry(comp,value='20')
        summary = Summary.objects.create(title='Проверка')
        summary.competitions.add(comp)
        with self.assertRaises(ValidationError):
            build_summary(summary)
        publish_results(comp.pk)
        with self.assertRaises(ValidationError):
            build_summary(summary)
        comp.summary_maximum = Decimal('40')
        comp.save()
        publish_results(comp.pk)
        self.assertEqual(build_summary(summary)['rows'][0]['average'],'50.00')

    def test_registry_suggestions_selection_and_organization_removed(self):
        comp = self.competition()
        response = self.client.get(reverse('suggest_people'),{'q':'иван'})
        self.assertEqual(response.json()['people'][0]['id'],str(self.person.pk))
        response = self.client.post(reverse('scoreboard',args=[comp.pk]),{'action':'manual','manual-person':str(self.person.pk)})
        self.assertEqual(response.status_code,302)
        self.assertEqual(comp.participants.get().person_id,self.person.pk)
        response = self.client.get(reverse('scoreboard',args=[comp.pk]))
        self.assertNotContains(response,'manual-organization')

    def test_merge_requires_confirmation_and_does_not_merge_namesakes_in_one_competition(self):
        other = Person.objects.create(full_name='ИВАНОВ  Иван')
        one,two = self.competition('Один'),self.competition('Два')
        self.entry(one)
        self.entry(two,other)
        for comp in (one,two): publish_results(comp.pk)
        response = self.client.post(reverse('directory'),{'people':[str(self.person.pk),str(other.pk)]})
        self.assertContains(response,'Подтвердите объединение')
        merge_people([self.person.pk,other.pk])
        summary = Summary.objects.create(title='Связанные')
        summary.competitions.set([one,two])
        self.assertEqual(build_summary(summary)['rows'][0]['count'],2)
        third = Person.objects.create(full_name='Иванов Иван')
        self.entry(one,third)
        canonical = Person.objects.filter(merged_into__isnull=True).exclude(pk=third.pk).get()
        with self.assertRaises(ValidationError): merge_people([canonical.pk,third.pk])

    def test_team_form_creates_roster_and_blocks_person_in_two_teams(self):
        comp = self.competition(kind='team')
        url = reverse('scoreboard',args=[comp.pk])
        payload = {'action':'manual','manual-name':'Команда','manual-members':[str(self.person.pk)],'manual-new_members':'Петров Пётр'}
        self.assertEqual(self.client.post(url,payload).status_code,302)
        entry = comp.participants.get()
        self.assertEqual(len(entry.roster),2)
        self.assertEqual(entry.attempts.count(),2)
        response = self.client.post(url,{**payload,'manual-name':'Другая'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(comp.participants.count(),1)

    def test_zip_round_trip_and_replacement_confirmation(self):
        comp = self.competition()
        comp.regulation.save('rules.pdf',ContentFile(b'%PDF-1.4\nRules'),save=True)
        entry = self.entry(comp,value='42.50')
        publish_results(comp.pk)
        file = export_archive([comp.pk])
        data = read_archive(file)
        self.assertNotIn('code_hash',json.dumps(data))
        self.assertEqual(len(data['competitions']),1)
        uuid = str(comp.backup_id)
        fingerprint = backup_fingerprint([uuid])
        with self.assertRaises(ValidationError):
            restore_archive(file,data,[uuid],self.admin,fingerprint,False)
        self.assertTrue(Participant.objects.filter(pk=entry.pk).exists())
        restore_archive(file,data,[uuid],self.admin,fingerprint,True)
        comp.refresh_from_db()
        replacement = comp.participants.get()
        self.assertEqual(replacement.person_id,self.person.pk)
        self.assertEqual(replacement.attempts.get(number=1).values,{str(comp.criteria.get().pk):'42.50'})
        self.assertEqual(comp.published_results[0]['total'],'42.50')
        self.assertEqual(comp.published_results[0]['participant_id'],replacement.pk)
        with comp.regulation.open('rb') as pdf: self.assertEqual(pdf.read(),b'%PDF-1.4\nRules')
        file.close()

    def test_restore_rejects_concurrent_change_and_invalid_zip_paths(self):
        comp = self.competition()
        file = export_archive([comp.pk])
        data = read_archive(file)
        fingerprint = backup_fingerprint([str(comp.backup_id)])
        comp.title = 'Изменено'
        comp.save()
        with self.assertRaises(ValidationError):
            restore_archive(file,data,[str(comp.backup_id)],self.admin,fingerprint,True)
        bad = io.BytesIO()
        with ZipFile(bad,'w') as zip:
            zip.writestr('../outside.pdf',b'%PDF-1.4')
        with self.assertRaises(ValidationError): read_archive(bad)
        file.close()

    def test_restore_after_deleting_tables_retains_directory_and_ties(self):
        comp = self.competition()
        self.entry(comp)
        publish_results(comp.pk)
        summary = Summary.objects.create(title='Сводка')
        summary.competitions.add(comp)
        publish_summary(summary.pk)
        file = export_archive([comp.pk]); data = read_archive(file)
        uuid = str(comp.backup_id)
        summary.delete(); comp.delete()
        restore_archive(file,data,[uuid],self.admin,backup_fingerprint([uuid]))
        restored = Competition.objects.get(backup_id=uuid)
        self.assertEqual(restored.participants.get().person_id,self.person.pk)
        self.assertEqual(Summary.objects.get().published_data['rows'][0]['average'],'100.00')
        file.close()

    def test_tools_require_admin_and_post_csrf(self):
        visitor = self.client_class()
        for name in ('tools','directory','suggest_people','backup_restore'):
            self.assertEqual(visitor.get(reverse(name)).status_code,302)
        csrf = self.client_class(enforce_csrf_checks=True); csrf.force_login(self.admin)
        self.assertEqual(csrf.post(reverse('backup_export'),{'all':'yes'}).status_code,403)
        self.assertEqual(csrf.post(reverse('backup_restore'),{}).status_code,403)

    def test_restore_failure_rolls_back_rows_and_new_pdf_files(self):
        from pathlib import Path
        comp = self.competition()
        comp.regulation.save('rules.pdf',ContentFile(b'%PDF-1.4\nRules'),save=True)
        entry = self.entry(comp)
        file = export_archive([comp.pk]); data = read_archive(file)
        before = {str(p) for p in Path(self.directory).rglob('*.pdf')}
        data['competitions'][0]['participants'][0]['attempts'][0]['values'] = {str(comp.criteria.get().pk):'-1'}
        with self.assertRaises(ValidationError):
            restore_archive(file,data,[str(comp.backup_id)],self.admin,backup_fingerprint([str(comp.backup_id)]),True)
        self.assertTrue(Participant.objects.filter(pk=entry.pk).exists())
        self.assertEqual({str(p) for p in Path(self.directory).rglob('*.pdf')},before)
        file.close()

    def test_malformed_json_is_reported_as_validation_error(self):
        for value in ([], {'format':'robojudge-tables','version':1,'files':{},'people':[],'teams':[],'summaries':[],'competitions':[{'backup_id':'bad'}]}):
            stream = io.BytesIO()
            with ZipFile(stream,'w') as zip:
                zip.writestr('manifest.json',json.dumps(value))
            with self.assertRaises(ValidationError): read_archive(stream)

    def test_summary_replacement_is_explicit_and_restores_source_selection(self):
        comp = self.competition()
        self.entry(comp); publish_results(comp.pk)
        summary = Summary.objects.create(title='Сохранённая сводка')
        summary.competitions.add(comp); publish_summary(summary.pk)
        file = export_archive([comp.pk]); data = read_archive(file)
        summary.title = 'Изменена'
        summary.save()
        restore_archive(file,data,[str(comp.backup_id)],self.admin,backup_fingerprint([str(comp.backup_id)]),True,[str(summary.pk)])
        summary.refresh_from_db()
        self.assertEqual(summary.title,'Сохранённая сводка')
        self.assertEqual(summary.competitions.get().pk,comp.pk)
        file.close()

    def test_zero_and_negative_results_count_but_missing_results_do_not(self):
        first,second,missing = self.competition('Ноль'),self.competition('Минус'),self.competition('Пропуск')
        self.entry(first,value='0')
        penalty = Criterion.objects.create(competition=second,name='Штраф',kind='penalty')
        entry = Participant.objects.create(competition=second,full_name=self.person.full_name,person=self.person)
        add_to_table(entry)
        reward = second.criteria.filter(kind='reward').get()
        save_attempt(entry.attempts.get(number=1).pk,second.pk,{'revision':'0','action':'complete',f'score_{reward.pk}':'0',f'score_{penalty.pk}':'5','minutes':'0','seconds':'1'},self.admin)
        self.entry(missing,value=None)
        for comp in (first,second,missing): publish_results(comp.pk)
        summary = Summary.objects.create(title='Ноль и минус')
        summary.competitions.set([first,second,missing])
        row = build_summary(summary)['rows'][0]
        self.assertEqual(row['count'],2)
        self.assertEqual(row['average'],'-2.50')
        self.assertEqual(row['values'],['0.00','-5.00',None])

    def test_equal_average_and_coverage_share_rank_with_gap(self):
        comp = self.competition()
        self.entry(comp)
        self.entry(comp,Person.objects.create(full_name='Равный Второй'))
        self.entry(comp,Person.objects.create(full_name='Ниже Третий'),'50')
        publish_results(comp.pk)
        summary = Summary.objects.create(title='Места')
        summary.competitions.add(comp)
        self.assertEqual([r['rank'] for r in build_summary(summary)['rows']],[1,1,3])

    def test_version_one_backup_import_preserves_retired_values(self):
        comp = self.competition()
        self.entry(comp)
        stream = export_archive([comp.pk])
        with ZipFile(stream) as archive:
            payload = json.loads(archive.read('manifest.json'))
        payload['version'] = 1
        source = payload['competitions'][0]
        source.pop('historical_data')
        source.update({'description':'Старое описание','field_pdf':'','condition_snapshot':{},'field_snapshot':{}})
        entry = source['participants'][0]
        entry.pop('historical_data')
        entry.update({'organization':'Старая организация','contact':'private','status':'accepted'})
        old = io.BytesIO()
        with ZipFile(old,'w') as archive:
            archive.writestr('manifest.json',json.dumps(payload))
        upgraded = read_archive(old)
        self.assertEqual(upgraded['version'],2)
        self.assertEqual(upgraded['competitions'][0]['participants'][0]['historical_data']['contact'],'private')
        self.assertNotIn('organization',upgraded['competitions'][0]['participants'][0])
        stream.close()
