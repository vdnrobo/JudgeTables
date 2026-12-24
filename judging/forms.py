from django import forms
from django.forms import inlineformset_factory

from .models import Competition, Criterion, Participant, Person, Team


class CompetitionForm(forms.ModelForm):
    class Meta:
        model = Competition
        fields = ['title', 'date', 'kind', 'regulation', 'summary_maximum', 'prize_threshold', 'winner_threshold']
        help_texts = {'summary_maximum':'Необязательно: если пусто, считается по максимумам критериев начисления.'}
        widgets = {
            'date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'regulation': forms.FileInput(attrs={'accept': 'application/pdf,.pdf'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['kind'].required = False
        if self.instance.pk and self.instance.participants.exists():
            self.fields['kind'].disabled = True

    def clean_kind(self):
        return self.cleaned_data.get('kind') or self.instance.kind or 'individual'


class CriterionEditorForm(forms.ModelForm):
    scoring_mode = forms.ChoiceField(label='Способ оценки', required=False, initial='bounded', choices=[('bounded', 'Баллы за задание'), ('repeated', 'Баллы за каждое выполнение'), ('free', 'Свободная оценка')])

    class Meta:
        model = Criterion
        fields = ['name', 'kind', 'score_limit', 'points_per_repeat', 'repeat_limit']
        widgets = {'name': forms.TextInput(attrs={'placeholder': 'Например, перемещение объектов'})}
        labels = {'name': 'Название задания', 'kind': 'Учёт баллов', 'repeat_limit': 'Сколько раз можно выполнить'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial['scoring_mode'] = 'repeated' if self.instance.is_repeated else 'bounded' if self.instance.score_limit is not None else 'free'

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get('scoring_mode')
        if mode == 'free':
            for field in ['score_limit', 'points_per_repeat', 'repeat_limit']:
                cleaned[field] = None
        elif mode == 'bounded':
            cleaned['points_per_repeat'] = cleaned['repeat_limit'] = None
            if cleaned.get('score_limit') is None:
                self.add_error('score_limit', 'Укажите максимум баллов за задание.')
        elif mode == 'repeated':
            cleaned['score_limit'] = None
            if cleaned.get('points_per_repeat') is None:
                self.add_error('points_per_repeat', 'Укажите баллы за одно выполнение.')
            if cleaned.get('repeat_limit') is None:
                self.add_error('repeat_limit', 'Укажите количество выполнений.')
        return cleaned


CriterionFormSet = inlineformset_factory(
    Competition, Criterion, form=CriterionEditorForm,
    extra=0, min_num=1, validate_min=True, max_num=40, validate_max=True,
    can_delete=True,
)


class ParticipantForm(forms.ModelForm):
    person = forms.ModelChoiceField(queryset=Person.objects.none(), required=False, widget=forms.HiddenInput)
    last_name = forms.CharField(label='Фамилия', max_length=100, required=False, widget=forms.TextInput(attrs={'autocomplete': 'off'}))
    first_name = forms.CharField(label='Имя', max_length=99, required=False, widget=forms.TextInput(attrs={'autocomplete': 'off'}))

    class Meta:
        model = Participant
        fields = ['person', 'last_name', 'first_name']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['person'].queryset = Person.objects.filter(merged_into__isnull=True)

    def clean(self):
        data = super().clean()
        if not data.get('person'):
            for name in ('last_name','first_name'):
                if not data.get(name):
                    self.add_error(name, 'Обязательное поле.')
        return data

    def save(self, commit=True):
        participant = super().save(commit=False)
        person = self.cleaned_data.get('person')
        participant.full_name = person.full_name if person else f"{self.cleaned_data['last_name']} {self.cleaned_data['first_name']}"
        if commit:
            self.attach_identity(participant)
            participant.save()
        return participant

    def attach_identity(self, participant, force_new=False):
        participant.person = None if force_new else self.cleaned_data.get('person')
        if not participant.person:
            participant.person = Person.objects.create(full_name=participant.full_name)


class PersonChoice(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        return f'{obj.full_name} · {str(obj.pk)[:6]}'


class TeamParticipantForm(forms.ModelForm):
    existing_team = forms.ModelChoiceField(label='Существующая команда', queryset=Team.objects.all(), required=False)
    name = forms.CharField(label='Название команды', max_length=200, required=False)
    members = PersonChoice(label='Участники из справочника', queryset=Person.objects.filter(merged_into__isnull=True), required=False)
    new_members = forms.CharField(label='Новые участники', required=False, widget=forms.Textarea(attrs={'rows':3,'placeholder':'Фамилия Имя — по одному в строке'}))

    class Meta:
        model = Participant
        fields = []

    def clean(self):
        data = super().clean()
        names = [' '.join(n.split()) for n in data.get('new_members','').splitlines() if n.strip()]
        if any(len(n)>200 or len(n.split()) != 2 for n in names):
            self.add_error('new_members', 'Каждая строка: Фамилия Имя, до 200 символов.')
        data['new_names'] = names
        if not data.get('existing_team'):
            if not data.get('name'):
                self.add_error('name', 'Укажите название.')
            if not data.get('members') and not names:
                self.add_error('members', 'Добавьте состав команды.')
        elif data.get('members') or names or data.get('name'):
            self.add_error(None, 'Выберите существующую команду либо заполните новую.')
        return data

    def save(self, commit=True):
        participant = super().save(commit=False)
        team = self.cleaned_data.get('existing_team')
        participant.full_name = team.name if team else self.cleaned_data['name']
        if commit:
            self.attach_identity(participant)
            participant.save()
        return participant

    def attach_identity(self, participant, force_new=False):
        from .directory import canonical_person
        team = self.cleaned_data.get('existing_team')
        members = list(team.members.all()) if team else list(self.cleaned_data.get('members', []))
        members += [Person.objects.create(full_name=name) for name in self.cleaned_data.get('new_names', [])]
        members = list({canonical_person(p).pk:canonical_person(p) for p in members}.values())
        if not members:
            raise forms.ValidationError('У команды должен быть состав.')
        member_ids = {str(p.pk) for p in members}
        for other in participant.competition.participants.all():
            if member_ids & {str(canonical_person(p['id']).pk) for p in other.roster}:
                raise forms.ValidationError('Участник уже состоит в другой команде этого соревнования.')
        if not team or force_new:
            team = Team.objects.create(name=participant.full_name)
            team.members.set(members)
        participant.team = team
        participant.roster = [{'id':str(p.pk), 'name':p.full_name} for p in members]
