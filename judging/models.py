from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from unicodedata import normalize

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models


def validate_pdf(upload):
    if Path(upload.name).suffix.lower() != '.pdf':
        raise ValidationError('Регламент должен быть файлом PDF.')
    if upload.size > 20 * 1024 * 1024:
        raise ValidationError('PDF не должен превышать 20 МБ.')
    position = upload.tell()
    upload.seek(0)
    signature = upload.read(5)
    upload.seek(position)
    if signature != b'%PDF-':
        raise ValidationError('Файл не содержит корректную сигнатуру PDF.')


def regulation_path(instance, filename):
    return f'regulations/{uuid4().hex}.pdf'


def field_path(instance, filename):
    return f'fields/{uuid4().hex}.pdf'


class AdministratorAccess(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    code_hash = models.CharField(max_length=256)
    failures = models.PositiveSmallIntegerField(default=0)
    first_failure = models.DateTimeField(null=True, blank=True)
    locked_until = models.DateTimeField(null=True, blank=True)


def normalized_name(value):
    return ' '.join(normalize('NFKC', value).casefold().replace('ё', 'е').split())


class Person(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    full_name = models.CharField('Фамилия и имя', max_length=200)
    name_key = models.CharField(max_length=200, db_index=True, editable=False)
    merged_into = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='aliases')

    class Meta:
        ordering = ['full_name', 'pk']

    def save(self, *args, **kwargs):
        self.name_key = normalized_name(self.full_name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.full_name


class Team(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    name = models.CharField('Название команды', max_length=200)
    members = models.ManyToManyField(Person, blank=True)

    class Meta:
        ordering = ['name', 'pk']

    def __str__(self):
        return self.name


class Competition(models.Model):
    prize_threshold = models.DecimalField('Призёр — от баллов', max_digits=14, decimal_places=2, null=True, blank=True)
    winner_threshold = models.DecimalField('Победитель — от баллов', max_digits=14, decimal_places=2, null=True, blank=True)
    historical_data = models.JSONField(default=dict, blank=True, editable=False)
    backup_id = models.UUIDField(unique=True, default=uuid4, editable=False)
    summary_maximum = models.DecimalField('Максимум для сводки', max_digits=14, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0.01'))])
    published_maximum = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    kind = models.CharField('Тип', max_length=12, choices=[('individual', 'Личное'), ('team', 'Командное')], default='individual')
    title = models.CharField('Название', max_length=200)
    date = models.DateField('Дата')
    regulation = models.FileField('Регламент PDF', upload_to=regulation_path, validators=[validate_pdf], blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='created_competitions')
    created_at = models.DateTimeField(auto_now_add=True)
    criteria_locked = models.BooleanField(default=False)
    published_results = models.JSONField(default=list, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-date', '-pk']

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.prize_threshold is not None and self.winner_threshold is not None and self.winner_threshold <= self.prize_threshold:
            raise ValidationError({'winner_threshold':'Порог победителя должен быть выше порога призёра.'})

    def award_for(self, total):
        if total is not None:
            if self.winner_threshold is not None and total >= self.winner_threshold:
                return 'winner'
            if self.prize_threshold is not None and total >= self.prize_threshold:
                return 'prizewinner'
        return 'participant'


class Criterion(models.Model):
    backup_id = models.UUIDField(unique=True, default=uuid4, editable=False)
    REWARD = 'reward'
    PENALTY = 'penalty'
    competition = models.ForeignKey(Competition, on_delete=models.CASCADE, related_name='criteria')
    name = models.CharField('Название критерия', max_length=120)
    kind = models.CharField('Тип', max_length=10, choices=[(REWARD, 'Баллы'), (PENALTY, 'Штраф')], default=REWARD)
    order = models.PositiveIntegerField('Порядок', default=0)
    score_limit = models.DecimalField('Максимум баллов', max_digits=11, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0.01'))])
    points_per_repeat = models.DecimalField(
        'Баллы за одно выполнение', max_digits=11, decimal_places=2,
        null=True, blank=True, validators=[MinValueValidator(Decimal('0.01'))],
        help_text='Например, 15. Оставьте оба поля повторений пустыми для свободной оценки.',
    )
    repeat_limit = models.PositiveIntegerField(
        'Максимум выполнений', null=True, blank=True, validators=[MinValueValidator(1)],
        help_text='Например, 2: обычный зачёт — 0, 15 или 30 баллов.',
    )

    class Meta:
        ordering = ['pk']

    def __str__(self):
        return self.name

    @property
    def is_repeated(self):
        return self.points_per_repeat is not None and self.repeat_limit is not None

    @property
    def maximum_score(self):
        return self.points_per_repeat * self.repeat_limit if self.is_repeated else self.score_limit

    def clean(self):
        super().clean()
        if (self.points_per_repeat is None) != (self.repeat_limit is None):
            raise ValidationError('Для повторяемого задания заполните и баллы за выполнение, и максимум выполнений.')
        if self.is_repeated and self.maximum_score > Decimal('999999999.99'):
            raise ValidationError('Суммарные баллы за повторения превышают технический предел 999999999,99.')


class Participant(models.Model):
    historical_data = models.JSONField(default=dict, blank=True, editable=False)
    backup_id = models.UUIDField(unique=True, default=uuid4, editable=False)
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.PROTECT, related_name='entries')
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.PROTECT, related_name='entries')
    roster = models.JSONField(default=list, blank=True)
    AWARD_CHOICES = [('participant', 'Участник'), ('prizewinner', 'Призёр'), ('winner', 'Победитель')]
    competition = models.ForeignKey(Competition, on_delete=models.CASCADE, related_name='participants')
    full_name = models.CharField('Фамилия и имя', max_length=200)
    in_table = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['full_name', 'pk']

    def __str__(self):
        return self.full_name


class Attempt(models.Model):
    author_label = models.CharField(max_length=200, blank=True)
    participant = models.ForeignKey(Participant, on_delete=models.CASCADE, related_name='attempts')
    number = models.PositiveSmallIntegerField()
    values = models.JSONField(default=dict, blank=True)
    partial_criteria = models.JSONField(default=list, blank=True)
    duration_cs = models.PositiveBigIntegerField(null=True, blank=True)
    completed = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['number']
        constraints = [
            models.UniqueConstraint(fields=['participant', 'number'], name='unique_participant_attempt'),
            models.CheckConstraint(condition=models.Q(number__in=[1, 2]), name='two_attempts_only'),
        ]

    def total(self, criteria):
        return sum((Decimal(self.values.get(str(c.pk), '0')) * (-1 if c.kind == Criterion.PENALTY else 1) for c in criteria), Decimal('0'))


class Summary(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    title = models.CharField('Название', max_length=200)
    competitions = models.ManyToManyField(Competition)
    published_data = models.JSONField(default=dict, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['title', 'pk']
