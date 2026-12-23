from uuid import UUID
from django.core.exceptions import ValidationError
from django.db import transaction
from .models import Person, Participant, normalized_name


def canonical_person(person):
    if not isinstance(person, Person):
        person = Person.objects.get(pk=UUID(str(person)))
    seen = set()
    while person.merged_into_id:
        if person.pk in seen:
            raise ValidationError('Циклическая связь участников.')
        seen.add(person.pk)
        person = person.merged_into
    return person


@transaction.atomic
def merge_people(ids):
    # Serialize registry merges; preserve original names and publication snapshots.
    list(Person.objects.select_for_update().order_by('pk'))
    people = list(Person.objects.filter(pk__in=ids, merged_into__isnull=True).order_by('pk'))
    if len(people)<2:
        raise ValidationError('Выберите хотя бы две записи.')
    keys = {normalized_name(p.full_name) for p in people}
    if len(keys) != 1:
        raise ValidationError('Объединять можно только совпадающие ФИ.')
    selected = {p.pk for p in people}
    seen_competitions = set()
    for entry in Participant.objects.select_related('person').all():
        ids_in_entry = {canonical_person(p['id']).pk for p in entry.roster}
        if entry.person_id:
            ids_in_entry.add(canonical_person(entry.person).pk)
        matches = ids_in_entry & selected
        if matches:
            if len(matches)>1 or entry.competition_id in seen_competitions:
                raise ValidationError('Эти записи участвуют в одном соревновании. Объединение недопустимо.')
            seen_competitions.add(entry.competition_id)
    target = people[0]
    Person.objects.filter(pk__in=[p.pk for p in people[1:]]).update(merged_into=target)
    return target
