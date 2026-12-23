"""Retire old settings without discarding their historical values or PDF paths."""
import json
from django.core.serializers.json import DjangoJSONEncoder
from django.db import migrations, models


def preserve(apps, schema_editor):
    db = schema_editor.connection.alias
    Competition = apps.get_model('judging','Competition')
    Entry = apps.get_model('judging','Participant')
    for comp in Competition.objects.using(db).all().iterator():
        values = {name:getattr(comp,name) for name in (
            'description','legacy_mode','condition_snapshot','field_snapshot',
            'condition_visible','field_visible','condition_published_at','field_published_at')}
        values['judge_user_ids'] = list(comp.judges.using(db).values_list('pk',flat=True))
        values['field_pdf'] = comp.field_pdf.name
        files = {comp.field_pdf.name,comp.condition_snapshot.get('pdf'),comp.field_snapshot.get('pdf')}
        comp.historical_data = json.loads(json.dumps({'fields':values,'files':sorted(files-{None,''})},cls=DjangoJSONEncoder))
        comp.save(using=db, update_fields=['historical_data'])
    for entry in Entry.objects.using(db).all().iterator():
        entry.historical_data = {name:getattr(entry,name) for name in ('organization','contact','status')}
        entry.save(using=db,update_fields=['historical_data'])
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')


def restore(apps, schema_editor):
    db = schema_editor.connection.alias
    Competition = apps.get_model('judging','Competition')
    Entry = apps.get_model('judging','Participant')
    User = apps.get_model('auth','User')
    for comp in Competition.objects.using(db).all().iterator():
        values = dict(comp.historical_data.get('fields',{}))
        judges = values.pop('judge_user_ids',[])
        if values:
            Competition.objects.using(db).filter(pk=comp.pk).update(**values)
        comp.judges.set(User.objects.using(db).filter(pk__in=judges))
    for entry in Entry.objects.using(db).all().iterator():
        values = {key:value for key,value in entry.historical_data.items() if key in ('organization','contact','status')}
        if values:
            Entry.objects.using(db).filter(pk=entry.pk).update(**values)
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')


class Migration(migrations.Migration):
    dependencies = [('judging','0012_competition_published_maximum_and_more')]
    operations = [
        migrations.AddField(model_name='competition',name='historical_data',field=models.JSONField(blank=True,default=dict,editable=False)),
        migrations.AddField(model_name='participant',name='historical_data',field=models.JSONField(blank=True,default=dict,editable=False)),
        migrations.RunPython(preserve,restore),
        migrations.RemoveField(model_name='competition',name='condition_published_at'),
        migrations.RemoveField(model_name='competition',name='condition_snapshot'),
        migrations.RemoveField(model_name='competition',name='condition_visible'),
        migrations.RemoveField(model_name='competition',name='description'),
        migrations.RemoveField(model_name='competition',name='field_pdf'),
        migrations.RemoveField(model_name='competition',name='field_published_at'),
        migrations.RemoveField(model_name='competition',name='field_snapshot'),
        migrations.RemoveField(model_name='competition',name='field_visible'),
        migrations.RemoveField(model_name='competition',name='judges'),
        migrations.RemoveField(model_name='competition',name='legacy_mode'),
        migrations.RemoveField(model_name='participant',name='organization'),
        migrations.RemoveField(model_name='participant',name='contact'),
        migrations.RemoveField(model_name='participant',name='status'),
    ]
