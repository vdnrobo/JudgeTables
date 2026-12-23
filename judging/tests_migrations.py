from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from .models import Competition
JUDGES_GROUP = "robojudge_judges"

class RemoveAccountsMigrationTests(TransactionTestCase):
    def test_remove_logins_preserves_results_and_privileged_accounts(self):
        executor = MigrationExecutor(connection)
        executor.migrate([('judging', '0007_resultacknowledgement')])
        old = executor.loader.project_state([('judging', '0007_resultacknowledgement')]).apps
        User = old.get_model('auth', 'User')
        GroupModel = old.get_model('auth', 'Group')
        profile = old.get_model('judging', 'ParticipantProfile')
        group, _ = GroupModel.objects.get_or_create(name='robojudge_participants')
        org = User.objects.create(username='migration-org', is_staff=True, password='preserved-password')
        judge = User.objects.create(username='migration-judge', password='judge-password')
        judge.groups.add(GroupModel.objects.get_or_create(name=JUDGES_GROUP)[0])
        student = User.objects.create(username='remove-student')
        author = User.objects.create(username='keep-author-record')
        for user in (org, judge, student, author):
            user.groups.add(group)
            profile.objects.create(user_id=user.pk, contact='private')
        snapshot = [{'participant_id': 1, 'full_name': 'Старое имя', 'total': '15'}]
        competition = old.get_model('judging', 'Competition').objects.create(title='Сохранить', date='2026-01-01', created_by_id=org.pk, regulation='regulations/saved.pdf', field_pdf='fields/saved.pdf', description='Архивное описание', published_results=snapshot)
        competition.judges.add(judge)
        person = old.get_model('judging', 'Participant').objects.create(competition_id=competition.pk, user_id=student.pk, full_name='Старое имя', organization='548', contact='private', status='accepted', in_table=True)
        attempt = old.get_model('judging', 'Attempt').objects.create(participant_id=person.pk, number=1, values={'1': '15'}, duration_cs=500, completed=True, revision=2, updated_by_id=author.pk)
        old.get_model('judging', 'ResultAcknowledgement').objects.create(participant_id=person.pk, result_hash='a'*64, confirmed_by_id=student.pk)
        try:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes('judging'))
            current = Competition.objects.get(pk=competition.pk)
            self.assertEqual([{key:row[key] for key in snapshot[0]} for row in current.published_results], snapshot)
            self.assertIn('person_uuid', current.published_results[0])
            self.assertEqual(current.regulation.name, 'regulations/saved.pdf')
            self.assertEqual(current.historical_data['fields']['description'], 'Архивное описание')
            self.assertIn('fields/saved.pdf', current.historical_data['files'])
            self.assertNotIn('judges', {field.name for field in current._meta.get_fields()})
            person = current.participants.get()
            self.assertEqual(person.full_name, 'Старое имя')
            self.assertEqual(person.historical_data['contact'], 'private')
            self.assertEqual(person.attempts.get().values, {'1': '15'})
            self.assertEqual(person.attempts.get().updated_by_id, author.pk)
            self.assertFalse(get_user_model().objects.filter(pk=student.pk).exists())
            self.assertEqual(get_user_model().objects.get(pk=org.pk).password, 'preserved-password')
            self.assertEqual(get_user_model().objects.get(pk=judge.pk).password, 'judge-password')
            disabled = get_user_model().objects.get(pk=author.pk)
            self.assertFalse(disabled.is_active)
            self.assertFalse(disabled.has_usable_password())
            self.assertNotIn('judging_participantprofile', connection.introspection.table_names())
            self.assertNotIn('judging_resultacknowledgement', connection.introspection.table_names())
        finally:
            latest = MigrationExecutor(connection)
            latest.migrate(latest.loader.graph.leaf_nodes('judging'))
