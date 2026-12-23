import uuid
from unicodedata import normalize
from django.db import migrations, models


def seed(apps, schema_editor):
    db = schema_editor.connection.alias
    Person = apps.get_model('judging', 'Person')
    Entry = apps.get_model('judging', 'Participant')
    Competition = apps.get_model('judging', 'Competition')
    for name in ('Competition', 'Criterion', 'Participant'):
        for obj in apps.get_model('judging', name).objects.using(db).all().iterator():
            obj.backup_id = uuid.uuid4()
            obj.save(using=db, update_fields=['backup_id'])
    for entry in Entry.objects.using(db).all().iterator():
        name = entry.full_name
        person = Person.objects.using(db).create(full_name=name, name_key=' '.join(normalize('NFKC', name).casefold().replace('ё','е').split()))
        entry.person_id = person.pk
        entry.save(using=db, update_fields=['person'])
    for competition in Competition.objects.using(db).all().iterator():
        entries = {e.pk:e for e in Entry.objects.using(db).filter(competition=competition)}
        for row in competition.published_results:
            entry = entries.get(row.get('participant_id'))
            if entry:
                row['entry_uuid'] = str(entry.backup_id)
                row['person_uuid'] = str(entry.person_id)
            else:
                name = row.get('full_name', 'Участник')
                person = Person.objects.using(db).create(full_name=name, name_key=' '.join(normalize('NFKC',name).casefold().replace('ё','е').split()))
                row['person_uuid'] = str(person.pk)
                row['entry_uuid'] = str(uuid.uuid4())
        competition.save(using=db, update_fields=['published_results'])
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')


class Migration(migrations.Migration):
    dependencies = [('judging','0010_attempt_author_label_competition_backup_id_and_more')]
    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
        *[migrations.AlterField(model_name=name, name='backup_id', field=models.UUIDField(default=uuid.uuid4, editable=False, unique=True)) for name in ('competition','criterion','participant')],
    ]
