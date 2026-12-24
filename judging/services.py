from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import Attempt, Competition, Participant, Person


class ConflictError(Exception):
    pass


def format_time(duration_cs):
    if duration_cs is None:
        return '—'
    minutes, seconds = divmod(duration_cs, 6000)
    return f'{minutes}:{seconds // 100:02d}.{seconds % 100:02d}'


def published_matrix(competition):
    """Transpose the published snapshot, without reading working attempt scores."""
    columns = []
    criteria = None
    for row in competition.published_results:
        best = next((a for a in row['attempts'] if a['number'] == row['best_number']), None)
        scores = best['scores'] if best else []
        if criteria is None:
            criteria = next((a['scores'] for a in row['attempts'] if a['scores']), None)
        columns.append({**row, 'scores': scores, 'award_status_label': row.get('award_status_label', 'Участник')})
    if criteria is None:
        criteria = [{'name': c.name, 'kind': c.kind} for c in competition.criteria.all()]
    rows = [{'name': c['name'], 'kind': c['kind'],
             'cells': [column['scores'][i] if i < len(column['scores']) else None
                       for column in columns]} for i, c in enumerate(criteria)]
    return {'columns': columns, 'rows': rows}


def parse_decimal(raw, label):
    try:
        value = Decimal(str(raw).strip().replace(',', '.'))
    except (InvalidOperation, ValueError):
        raise ValidationError(f'{label}: введите число.')
    if not value.is_finite() or value < 0 or value > Decimal('999999999.99'):
        raise ValidationError(f'{label}: введите число от 0 до 999999999,99.')
    if value != value.quantize(Decimal('0.01')):
        raise ValidationError(f'{label}: не более двух знаков после запятой.')
    return value


@transaction.atomic
def add_to_table(participant):
    # Keep participant changes in the same lock order as saves and publication.
    competition = Competition.objects.select_for_update().get(pk=participant.competition_id)
    participant = Participant.objects.select_for_update().get(pk=participant.pk)
    participant.in_table = True
    participant.save(update_fields=['in_table'])
    for number in (1, 2):
        Attempt.objects.get_or_create(participant=participant, number=number)


@transaction.atomic
def save_attempt(attempt_id, competition_id, data, user):
    competition = Competition.objects.select_for_update().get(pk=competition_id)
    attempt = Attempt.objects.select_related('participant').get(pk=attempt_id, participant__competition=competition)
    if not attempt.participant.in_table:
        raise ValidationError('Участник не включён в таблицу.')
    try:
        revision = int(data.get('revision', ''))
    except (TypeError, ValueError):
        raise ConflictError('Версия записи отсутствует. Обновите страницу.')
    if revision != attempt.revision:
        raise ConflictError('Другой администратор уже изменил эту попытку. Обновите страницу и проверьте новые значения.')
    action = data.get('action')
    if action not in ('draft', 'complete'):
        raise ValidationError('Неизвестное действие.')
    completed = action == 'complete'
    criteria = list(competition.criteria.all())
    if not criteria:
        raise ValidationError('Организатор должен добавить критерии.')
    values = {}
    partial_criteria = []
    for criterion in criteria:
        raw = str(data.get(f'score_{criterion.pk}', '')).strip()
        if raw:
            value = parse_decimal(raw, criterion.name)
            if criterion.maximum_score is not None and value > criterion.maximum_score:
                raise ValidationError(f'«{criterion.name}»: максимум {criterion.maximum_score} баллов.')
            if criterion.is_repeated and value % criterion.points_per_repeat != 0:
                partial_criteria.append(str(criterion.pk))
            values[str(criterion.pk)] = str(value)
        elif completed:
            raise ValidationError(f'Заполните критерий «{criterion.name}». Для отсутствия баллов введите 0.')
    minutes = str(data.get('minutes', '')).strip()
    seconds = str(data.get('seconds', '')).strip()
    duration = None
    if minutes or seconds:
        if not minutes or not seconds:
            raise ValidationError('Укажите обе части времени: минуты и секунды.')
        if not minutes.isascii() or not minutes.isdigit() or len(minutes) > 6:
            raise ValidationError('Минуты должны быть целым числом от 0 до 999999.')
        sec = parse_decimal(seconds, 'Секунды')
        if sec >= 60:
            raise ValidationError('Секунды должны быть меньше 60.')
        duration = int(minutes) * 6000 + int(sec * 100)
    elif completed:
        raise ValidationError('Для завершения попытки укажите время.')
    now = timezone.now()
    changed = Attempt.objects.filter(pk=attempt.pk, revision=revision).update(
        values=values, partial_criteria=partial_criteria, duration_cs=duration, completed=completed,
        revision=F('revision') + 1, updated_by=user, updated_at=now,
    )
    if not changed:
        raise ConflictError('Попытка изменена другим администратором. Обновите страницу.')
    if not competition.criteria_locked:
        competition.criteria_locked = True
        competition.save(update_fields=['criteria_locked'])


def ranking(competition):
    criteria = list(competition.criteria.all())
    participants = competition.participants.filter(in_table=True).prefetch_related('attempts__updated_by')
    rows = []
    for participant in participants:
        attempts = list(participant.attempts.all())
        valid = [a for a in attempts if a.completed and a.duration_cs is not None and all(str(c.pk) in a.values for c in criteria)]
        best = max(valid, key=lambda a: (a.total(criteria), -a.duration_cs, -a.number), default=None)
        total = best.total(criteria) if best else None
        award = competition.award_for(total)
        rows.append({'participant': participant, 'attempts': attempts, 'best': best,
                     'total': total, 'rank': None, 'award_status':award,
                     'award_status_label':dict(Participant.AWARD_CHOICES)[award]})
    rows.sort(key=lambda row: (row['best'] is None, -(row['total'] or Decimal(0)), row['best'].duration_cs if row['best'] else 0, row['participant'].full_name, row['participant'].pk))
    previous_key, previous_rank = None, None
    for index, row in enumerate(rows, 1):
        if row['best'] is not None:
            key = (row['total'], row['best'].duration_cs)
            row['rank'] = previous_rank if key == previous_key else index
            previous_key, previous_rank = key, row['rank']
    return rows


def result_from_row(row, criteria):
    best = row['best']
    return {
        'participant_id': row['participant'].pk,
        'entry_uuid':str(row['participant'].backup_id),
        'person_uuid':str(row['participant'].person_id) if row['participant'].person_id else None,
        'team_uuid':str(row['participant'].team_id) if row['participant'].team_id else None,
        'members':row['participant'].roster,
        'rank': row['rank'], 'full_name': row['participant'].full_name,
        'award_status': row['award_status'],
        'award_status_label': row['award_status_label'],
        'total': str(row['total']) if best else None,
        'time': format_time(best.duration_cs) if best else '—',
        'best_number': best.number if best else None,
        'attempts': [{
            'number': a.number, 'completed': a.completed,
            'total': str(a.total(criteria)) if a.completed else None,
            'time': format_time(a.duration_cs) if a.completed else '—',
            'scores': [{'name': c.name, 'kind': c.kind, 'value': a.values.get(str(c.pk), '—'),
                        'partial': str(c.pk) in a.partial_criteria,
                        'points_per_repeat': str(c.points_per_repeat) if c.is_repeated else None,
                        'repeat_limit': c.repeat_limit if c.is_repeated else None,
                        } for c in criteria] if a.completed else [],
        } for a in row['attempts']],
    }


@transaction.atomic
def publish_results(competition_id):
    competition = Competition.objects.select_for_update().get(pk=competition_id)
    if competition.kind == 'individual':
        for entry in competition.participants.filter(person__isnull=True):
            entry.person = Person.objects.create(full_name=entry.full_name)
            entry.save(update_fields=['person'])
    rows = ranking(competition)
    criteria = list(competition.criteria.all())
    snapshot = [result_from_row(row, criteria) for row in rows]
    competition.published_results = snapshot
    competition.published_at = timezone.now()
    rewards = [c for c in criteria if c.kind == 'reward']
    competition.published_maximum = competition.summary_maximum
    if competition.published_maximum is None and rewards and all(c.maximum_score is not None for c in rewards):
        competition.published_maximum = sum(c.maximum_score for c in rewards)
    competition.save(update_fields=['published_results', 'published_at', 'published_maximum'])
