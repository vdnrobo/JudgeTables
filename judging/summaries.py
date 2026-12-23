from decimal import Decimal, localcontext, ROUND_HALF_UP
from fractions import Fraction

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .directory import canonical_person
from .models import Competition, Person, Summary


def display_fraction(value):
    with localcontext() as context:
        context.prec = 40
        return str((Decimal(value.numerator)/Decimal(value.denominator)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def build_summary(summary):
    competitions = list(summary.competitions.all().order_by('date','pk'))
    if not competitions:
        raise ValidationError('Выберите соревнования.')
    people = {}
    columns = []
    for index, competition in enumerate(competitions):
        if not competition.published_at:
            raise ValidationError(f'«{competition.title}»: сначала опубликуйте результаты.')
        maximum = competition.published_maximum
        if maximum is None or maximum <= 0:
            raise ValidationError(f'«{competition.title}»: задайте максимум для сводки и обновите публикацию результатов.')
        columns.append({'id':str(competition.backup_id), 'title':competition.title, 'published_at':competition.published_at.isoformat()})
        for row in competition.published_results:
            identities = row.get('members',[]) if competition.kind == 'team' else [{'id':row.get('person_uuid'), 'name':row.get('full_name','')}]
            if row.get('total') is None:
                continue
            if Decimal(row['total']) > maximum:
                raise ValidationError(f'«{competition.title}»: результат превышает максимум для сводки. Проверьте максимум и обновите публикацию.')
            percentage = Fraction(Decimal(row['total'])) / Fraction(maximum) * 100
            for identity in identities:
                if not identity.get('id'):
                    raise ValidationError(f'«{competition.title}»: обновите публикацию результатов для привязки участников.')
                try:
                    person = canonical_person(identity['id'])
                except Person.DoesNotExist:
                    raise ValidationError('Участник публикации отсутствует в справочнике.')
                key = str(person.pk)
                record = people.setdefault(key, {'person_uuid':key, 'name':person.full_name, 'values':[None]*len(competitions)})
                old = record['values'][index]
                # A person counts only once per competition, even in an old
                # snapshot containing multiple entries. Use the best score.
                if old is None or percentage > old:
                    record['values'][index] = percentage
    rows = []
    for record in people.values():
        present = [v for v in record['values'] if v is not None]
        record['count'] = len(present)
        record['average_exact'] = sum(present, Fraction(0)) / len(present)
        rows.append(record)
    rows.sort(key=lambda row:(-row['average_exact'], -row['count'], row['name'], row['person_uuid']))
    previous = None
    rank = None
    for index, row in enumerate(rows, 1):
        tie_key = (row['average_exact'], row['count'])
        if tie_key != previous:
            rank = index
        previous = tie_key
        row['rank'] = rank
        row['average'] = display_fraction(row.pop('average_exact'))
        row['values'] = [display_fraction(v) if v is not None else None for v in row['values']]
    return {'columns':columns, 'rows':rows, 'rule':'average-percentage-then-count-v1'}


@transaction.atomic
def publish_summary(summary_id):
    summary = Summary.objects.select_for_update().get(pk=summary_id)
    list(Competition.objects.select_for_update().filter(summary=summary).order_by('pk'))
    summary.published_data = build_summary(summary)
    summary.published_at = timezone.now()
    summary.save(update_fields=['published_data','published_at'])
