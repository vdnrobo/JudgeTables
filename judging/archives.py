"""Portable table backups. No accounts, PIN hashes or server settings."""
import hashlib
import json
import tempfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
from uuid import UUID, uuid4
from zipfile import ZipFile, BadZipFile, ZIP_DEFLATED

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction

from .directory import canonical_person
from .models import Attempt, Competition, Criterion, Participant, Person, Team, Summary

MAX_ARCHIVE = 256 * 1024 * 1024
MAX_EXPANDED = 512 * 1024 * 1024


def validate_contents(data):
    from .services import parse_decimal
    people = {str(UUID(p['id'])) for p in data['people']}
    teams = {str(UUID(t['id'])) for t in data['teams']}
    def person_reference(value):
        if str(UUID(value)) not in people:
            raise ValidationError('В архиве отсутствует участник справочника.')
    def roster(values):
        if not isinstance(values,list):
            raise ValidationError('Неверный состав команды.')
        for item in values:
            person_reference(item['id'])
            if not isinstance(item['name'],str) or len(item['name'])>200:
                raise ValidationError('Некорректное имя.')
    for person in data['people']:
        if person.get('merged_into'):
            person_reference(person['merged_into'])
    for team in data['teams']:
        for person in team['members']:
            person_reference(person)
    entry_uuids, criterion_uuids = set(), set()
    total_entries = 0
    comp_uuids = {str(UUID(c['backup_id'])) for c in data['competitions']}
    for summary in data['summaries']:
        if not isinstance(summary['title'],str) or not summary['title'] or len(summary['title'])>200 or not isinstance(summary['published_data'],dict):
            raise ValidationError('Некорректная сводка.')
        if not isinstance(summary['competitions'],list) or not set(summary['competitions'])<=comp_uuids:
            raise ValidationError('В архиве отсутствует соревнование сводки.')
    for comp in data['competitions']:
        if not isinstance(comp['title'],str) or not comp['title'] or len(comp['title'])>200 or comp['kind'] not in ('individual','team'):
            raise ValidationError('Некорректное соревнование.')
        date.fromisoformat(comp['date'])
        if not isinstance(comp['criteria'],list) or len(comp['criteria'])>40 or not isinstance(comp['participants'],list) or not isinstance(comp['published_results'],list):
            raise ValidationError('Некорректная таблица.')
        criteria = {str(c['id']):c for c in comp['criteria']}
        if len(criteria)!=len(comp['criteria']):
            raise ValidationError('Повторяются критерии.')
        for criterion in comp['criteria']:
            key = str(UUID(criterion['backup_id']))
            if key in criterion_uuids:
                raise ValidationError('Повторяется идентификатор критерия.')
            criterion_uuids.add(key)
        total_entries += len(comp['participants'])
        if total_entries>10000:
            raise ValidationError('В одном архиве допускается до 10000 записей участников.')
        for entry in comp['participants']:
            key = str(UUID(entry['backup_id']))
            if key in entry_uuids:
                raise ValidationError('Повторяется идентификатор записи участника.')
            entry_uuids.add(key)
            if entry.get('person'):
                person_reference(entry['person'])
            if entry.get('team') and str(UUID(entry['team'])) not in teams:
                raise ValidationError('Неизвестная команда.')
            roster(entry['roster'])
            if not isinstance(entry['attempts'],list) or len(entry['attempts'])>2:
                raise ValidationError('Должно быть не больше двух попыток.')
            numbers = set()
            for attempt in entry['attempts']:
                if attempt['number'] not in (1,2) or attempt['number'] in numbers or type(attempt['completed']) is not bool:
                    raise ValidationError('Некорректная попытка.')
                numbers.add(attempt['number'])
                if type(attempt['revision']) is not int or not 0 <= attempt['revision'] <= 2147483647:
                    raise ValidationError('Неверная версия попытки.')
                duration = attempt['duration_cs']
                if duration is not None and (type(duration) is not int or not 0<=duration<=5999999999):
                    raise ValidationError('Некорректное время.')
                if not isinstance(attempt['values'],dict) or not set(attempt['values']) <= set(criteria):
                    raise ValidationError('Неизвестный критерий в попытке.')
                if attempt['completed'] and (duration is None or set(attempt['values']) != set(criteria)):
                    raise ValidationError('Завершённая попытка заполнена не полностью.')
                for value in attempt['values'].values():
                    if not isinstance(value,str):
                        raise ValidationError('Неверный формат баллов.')
                    parse_decimal(value,'Баллы')
        for row in comp['published_results']:
            if not isinstance(row['full_name'],str) or not isinstance(row['attempts'],list):
                raise ValidationError('Неверный снимок результатов.')
            if row.get('person_uuid'):
                person_reference(row['person_uuid'])
            roster(row.get('members',[]))
            if row.get('total') is not None:
                total = Decimal(row['total'])
                if not total.is_finite() or abs(total)>Decimal('40000000000'):
                    raise ValidationError('Некорректная сумма в публикации.')
        history = comp.get('historical_data',{})
        if not isinstance(history,dict) or not isinstance(history.get('files',[]),list):
            raise ValidationError('Некорректные архивные данные.')
        for name in [comp.get('regulation'), *history.get('files',[])]:
            if name and name not in data['files']:
                raise ValidationError('Отсутствует PDF из резервной копии.')


def fields(obj, exclude=()):
    result = {}
    for field in obj._meta.concrete_fields:
        if field.name in exclude:
            continue
        value = getattr(obj,field.attname)
        result[field.name] = value.name if hasattr(value,'storage') else value
    return result


def backup_fingerprint(ids):
    data = []
    for comp in Competition.objects.filter(backup_id__in=ids).order_by('pk'):
        data.append([fields(comp), list(comp.criteria.values()), list(comp.participants.values()), list(Attempt.objects.filter(participant__competition=comp).order_by('pk').values())])
    data.append(list(Summary.objects.order_by('pk').values('id','title','published_at','published_data')))
    return hashlib.sha256(json.dumps(data,cls=DjangoJSONEncoder,sort_keys=True).encode()).hexdigest()


@transaction.atomic
def export_archive(ids):
    competitions = list(Competition.objects.select_for_update().filter(pk__in=ids).order_by('pk'))
    if not competitions:
        raise ValidationError('Выберите хотя бы одну таблицу.')
    comp_ids = {c.pk for c in competitions}
    manifest = {'format':'robojudge-tables', 'version':2, 'competitions':[], 'people':[], 'teams':[], 'summaries':[], 'files':{}}
    persons, teams, file_names = set(), set(), set()
    for comp in competitions:
        item = fields(comp, ('id','created_by'))
        item['criteria'] = [fields(c) for c in comp.criteria.all()]
        for criterion in item['criteria']:
            criterion.pop('competition')
        item['participants'] = []
        for entry in comp.participants.prefetch_related('attempts__updated_by'):
            row = fields(entry, ('competition',))
            row['attempts'] = []
            if entry.person_id:
                persons.add(str(entry.person_id))
            if entry.team_id:
                teams.add(str(entry.team_id))
            persons.update(p['id'] for p in entry.roster)
            for attempt in entry.attempts.all():
                attempt_data = fields(attempt, ('id','participant','updated_by'))
                attempt_data['author_label'] = attempt.author_label or (attempt.updated_by.get_full_name() or attempt.updated_by.username if attempt.updated_by else '')
                row['attempts'].append(attempt_data)
            item['participants'].append(row)
        for row in comp.published_results:
            if row.get('person_uuid'):
                persons.add(row['person_uuid'])
            if row.get('team_uuid'):
                teams.add(row['team_uuid'])
            persons.update(p['id'] for p in row.get('members',[]))
        file_names.update([comp.regulation.name,*comp.historical_data.get('files',[])])
        manifest['competitions'].append(item)
    for summary in Summary.objects.prefetch_related('competitions').all():
        source_ids = {c.pk for c in summary.competitions.all()}
        if source_ids and source_ids <= comp_ids:
            manifest['summaries'].append({**fields(summary), 'competitions':[str(c.backup_id) for c in summary.competitions.all()]})
            persons.update(r['person_uuid'] for r in summary.published_data.get('rows',[]))
    if comp_ids == set(Competition.objects.values_list('pk',flat=True)):
        persons.update(str(pk) for pk in Person.objects.values_list('pk',flat=True))
        teams.update(str(pk) for pk in Team.objects.values_list('pk',flat=True))
    for team in Team.objects.filter(pk__in=teams).prefetch_related('members'):
        member_ids = [str(p.pk) for p in team.members.all()]
        persons.update(member_ids)
        manifest['teams'].append({'id':str(team.pk),'name':team.name,'members':member_ids})
    while True:
        before = set(persons)
        persons.update(str(pk) for pk in Person.objects.filter(pk__in=persons,merged_into__isnull=False).values_list('merged_into_id',flat=True))
        if before==persons:
            break
    manifest['people'] = [fields(p) for p in Person.objects.filter(pk__in=persons)]
    output = tempfile.SpooledTemporaryFile(max_size=8*1024*1024,mode='w+b')
    total_size = 0
    try:
        with ZipFile(output,'w',ZIP_DEFLATED) as archive:
            storage = Competition._meta.get_field('regulation').storage
            for name in sorted(file_names - {None,''}):
                if not storage.exists(name):
                    raise ValidationError('Не найден PDF, на который ссылается таблица. Проверьте файлы на сервере.')
                size = storage.size(name)
                total_size += size
                if size>20*1024*1024 or total_size>MAX_EXPANDED-32*1024*1024:
                    raise ValidationError('Архив слишком большой. Выберите меньше таблиц.')
                archive_name = f'pdf/{uuid4().hex}.pdf'
                manifest['files'][name] = archive_name
                with storage.open(name,'rb') as source, archive.open(archive_name,'w') as target:
                    for chunk in iter(lambda:source.read(1024*1024),b''):
                        target.write(chunk)
            archive.writestr('manifest.json',json.dumps(manifest,cls=DjangoJSONEncoder,ensure_ascii=False))
        if output.tell()>MAX_ARCHIVE:
            raise ValidationError('Архив слишком большой. Выберите меньше таблиц.')
        output.seek(0)
        return output
    except Exception:
        output.close()
        raise


def read_archive(file):
    try:
        with ZipFile(file) as archive:
            entries = archive.infolist()
            names = [e.filename for e in entries]
            if len(entries)>10000 or len(names)!=len(set(names)) or sum(e.file_size for e in entries)>MAX_EXPANDED:
                raise ValidationError('Превышены ограничения архива.')
            for entry in entries:
                path = PurePosixPath(entry.filename)
                if path.is_absolute() or '..' in path.parts or '\\' in entry.filename or (entry.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValidationError('Небезопасные пути в архиве.')
            if 'manifest.json' not in names or archive.getinfo('manifest.json').file_size>32*1024*1024:
                raise ValidationError('Отсутствует описание архива или оно слишком большое.')
            data = json.loads(archive.read('manifest.json'))
            if not isinstance(data,dict) or not isinstance(data.get('files'),dict):
                raise ValidationError('Неверное описание архива.')
            if data.get('format')!='robojudge-tables' or data.get('version') not in (1,2):
                raise ValidationError('Этот формат резервной копии не поддерживается.')
            if data['version']==1:
                from .backup_compat import upgrade_v1
                data = upgrade_v1(data)
            for comp in data['competitions']:
                comp.setdefault('prize_threshold',None)
                comp.setdefault('winner_threshold',None)
                for entry in comp['participants']:
                    if 'award_status' in entry:
                        entry.setdefault('historical_data',{})['award_status'] = entry.pop('award_status')
            for section in ('people','teams','competitions','summaries'):
                values = data[section]
                if not isinstance(values,list) or len(values)>10000:
                    raise ValidationError('Неверное содержимое архива.')
                keys = [str(UUID(str(r['backup_id'] if section=='competitions' else r['id']))) for r in values]
                if len(keys)!=len(set(keys)):
                    raise ValidationError('В архиве повторяются идентификаторы.')
            for original,name in data['files'].items():
                if not isinstance(original,str) or not name.startswith('pdf/') or not name.endswith('.pdf') or name not in names:
                    raise ValidationError('Неверная ссылка на PDF.')
                if archive.getinfo(name).file_size>20*1024*1024:
                    raise ValidationError('PDF больше 20 МБ.')
                with archive.open(name) as pdf:
                    if pdf.read(5)!=b'%PDF-':
                        raise ValidationError('Некорректный PDF в архиве.')
            validate_contents(data)
            return data
    except (BadZipFile, KeyError, TypeError, ValueError, UnicodeError, RuntimeError, OSError, AttributeError, RecursionError, NotImplementedError, InvalidOperation) as error:
        raise ValidationError('Не удалось прочитать резервную копию RoboJudge.') from error


def assign_fields(obj, values, exclude=()):
    allowed = {f.name:f for f in obj._meta.concrete_fields if f.name not in exclude}
    for name, value in values.items():
        if name not in allowed:
            continue
        field = allowed[name]
        setattr(obj,field.attname,field.to_python(value))


def restore_archive(file, data, selected, user, fingerprint, confirmed=False, summary_ids=None):
    selected = set(selected)
    sources = [c for c in data['competitions'] if c['backup_id'] in selected]
    selected_summaries = {str(s['id']) for s in data['summaries'] if set(s['competitions'])<=selected} if summary_ids is None else set(summary_ids)
    summaries = [s for s in data['summaries'] if str(s['id']) in selected_summaries]
    if len(summaries)!=len(selected_summaries) or any(not set(s['competitions'])<=selected for s in summaries):
        raise ValidationError('Для восстановления сводки отметьте все её соревнования либо снимите отметку со сводки.')
    if not sources or len(sources)!=len(selected):
        raise ValidationError('Выберите таблицы из архива.')
    storage = Competition._meta.get_field('regulation').storage
    created_files = []
    try:
        with transaction.atomic(), ZipFile(file) as archive:
            # Summary publication uses summary -> competition lock order.
            list(Summary.objects.select_for_update().order_by('pk'))
            existing = list(Competition.objects.select_for_update().filter(backup_id__in=[c['backup_id'] for c in data['competitions']]).order_by('pk'))
            if backup_fingerprint([c['backup_id'] for c in data['competitions']]) != fingerprint:
                raise ValidationError('Данные сайта изменились после предпросмотра. Загрузите архив заново.')
            if (any(str(c.backup_id) in selected for c in existing) or Summary.objects.filter(pk__in=selected_summaries).exists()) and not confirmed:
                raise ValidationError('Подтвердите замену существующих таблиц.')
            new_people = set()
            for row in data['people']:
                person, created = Person.objects.get_or_create(pk=UUID(row['id']), defaults={'full_name':row['full_name']})
                if created:
                    person.full_clean()
                    new_people.add(str(person.pk))
            for row in data['people']:
                if row['id'] in new_people and row.get('merged_into'):
                    Person.objects.filter(pk=row['id']).update(merged_into_id=UUID(row['merged_into']))
            for row in data['people']:
                canonical_person(row['id'])
            for row in data['teams']:
                team, created = Team.objects.get_or_create(pk=UUID(row['id']),defaults={'name':row['name']})
                if created:
                    team.full_clean()
                    team.members.set([UUID(p) for p in row['members']])
            saved = {}
            file_map = {}
            def restore_file(name):
                if not name:
                    return ''
                if name not in file_map:
                    member = data['files'].get(name)
                    if not member:
                        raise ValidationError('В архиве отсутствует требуемый PDF.')
                    destination = storage.save(f'regulations/restored/{uuid4().hex}.pdf',ContentFile(archive.read(member)))
                    created_files.append(destination)
                    file_map[name] = destination
                return file_map[name]
            for source in sources:
                comp = Competition.objects.filter(backup_id=source['backup_id']).first()
                if comp is None:
                    comp = Competition(created_by=user,backup_id=source['backup_id'])
                else:
                    comp.participants.all().delete()
                    comp.criteria.all().delete()
                assign_fields(comp,source,exclude=('id','created_by','regulation','published_results'))
                comp.regulation = restore_file(source.get('regulation'))
                def rewrite_assets(value):
                    if isinstance(value,dict):
                        return {key:rewrite_assets(item) for key,item in value.items()}
                    if isinstance(value,list):
                        return [rewrite_assets(item) for item in value]
                    return restore_file(value) if isinstance(value,str) and value in data['files'] else value
                comp.historical_data = rewrite_assets(comp.historical_data)
                try:
                    comp.full_clean()
                finally:
                    comp.regulation.close()
                comp.save()
                if source.get('created_at'):
                    Competition.objects.filter(pk=comp.pk).update(created_at=source['created_at'])
                saved[str(comp.backup_id)] = comp
                criterion_ids = {}
                for row in source['criteria']:
                    criterion = Criterion(competition=comp)
                    assign_fields(criterion,row,exclude=('id','competition'))
                    criterion.full_clean()
                    criterion.save()
                    criterion_ids[str(row['id'])] = str(criterion.pk)
                participant_ids = {}
                for row in source['participants']:
                    participant = Participant(competition=comp)
                    assign_fields(participant,row,exclude=('id','competition','created_at'))
                    participant.full_clean()
                    participant.save()
                    if row.get('created_at'):
                        Participant.objects.filter(pk=participant.pk).update(created_at=row['created_at'])
                    participant_ids[row['id']] = participant.pk
                    for raw_attempt in row['attempts']:
                        attempt = Attempt(participant=participant)
                        assign_fields(attempt,raw_attempt,exclude=('id','participant','updated_by','values','partial_criteria'))
                        try:
                            attempt.values = {criterion_ids[str(key)]:value for key,value in raw_attempt['values'].items()}
                            attempt.partial_criteria = [criterion_ids[str(key)] for key in raw_attempt['partial_criteria']]
                        except KeyError:
                            raise ValidationError('Попытка ссылается на неизвестный критерий.')
                        attempt.full_clean()
                        from .services import parse_decimal
                        for value in attempt.values.values():
                            parse_decimal(str(value),'Баллы')
                        attempt.save()
                comp.published_results = source['published_results']
                for row in comp.published_results:
                    if row.get('participant_id') in participant_ids:
                        row['participant_id'] = participant_ids[row['participant_id']]
                comp.criteria_locked = comp.criteria_locked or Attempt.objects.filter(participant__competition=comp,revision__gt=0).exists()
                comp.save(update_fields=['published_results','criteria_locked'])
            for row in summaries:
                summary, created = Summary.objects.get_or_create(pk=row['id'],defaults={'title':row['title']})
                assign_fields(summary,row,exclude=('id',))
                summary.full_clean()
                summary.save()
                summary.competitions.set([saved[key] for key in row['competitions']])
        return len(sources)
    except Exception:
        for name in created_files:
            storage.delete(name)
        raise
