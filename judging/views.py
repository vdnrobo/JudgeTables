from functools import wraps
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core import signing
from django.db import OperationalError, transaction
from django.http import FileResponse, JsonResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_http_methods

from .forms import CompetitionForm, CriterionFormSet, ParticipantForm, TeamParticipantForm
from .models import Attempt, Competition, Participant, Summary, normalized_name
from .services import ConflictError, add_to_table, format_time, publish_results, published_matrix, ranking, save_attempt
from .access import is_administrator


def administrator_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_administrator(request.user):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return wrapped


def home(request):
    return render(request, 'judging/home.html', {'competitions': Competition.objects.all(), 'competition_count': Competition.objects.count(), 'summaries':Summary.objects.filter(published_at__isnull=False)})


def competition_detail(request, pk):
    competition = get_object_or_404(Competition, pk=pk)
    return render(request, 'judging/detail.html', {'competition': competition,
        'regulation_available': bool(competition.regulation),
        'result_matrix': published_matrix(competition) if competition.published_at else None,
        'participant_count': competition.participants.count()})


def regulation(request, pk):
    competition = get_object_or_404(Competition, pk=pk)
    if not competition.regulation:
        raise Http404
    try:
        response = FileResponse(competition.regulation.open('rb'), content_type='application/pdf', filename=f'regulation-{pk}.pdf')
        response['Cache-Control'] = 'private, no-store'
        return response
    except FileNotFoundError:
        raise Http404


@administrator_required
def competition_edit(request, pk=None):
    competition = get_object_or_404(Competition, pk=pk) if pk else Competition(created_by=request.user)
    if request.method == 'POST':
        try:
            with transaction.atomic():
                if pk:
                    competition = Competition.objects.select_for_update().get(pk=pk)
                form = CompetitionForm(request.POST, request.FILES, instance=competition)
                formset = None if competition.criteria_locked else CriterionFormSet(request.POST, instance=competition, prefix='criteria')
                valid = form.is_valid()
                if formset is not None:
                    valid = formset.is_valid() and valid
                if valid:
                    competition = form.save()
                    if formset is not None:
                        formset.instance = competition
                        formset.save()
                    messages.success(request, 'Соревнование сохранено.')
                    return redirect('scoreboard', pk=competition.pk)
        except OperationalError:
            messages.error(request, 'Данные сейчас сохраняет другой пользователь. Повторите сохранение.')
            form = CompetitionForm(request.POST, request.FILES, instance=competition)
            formset = None if competition.criteria_locked else CriterionFormSet(request.POST, instance=competition, prefix='criteria')
    else:
        form = CompetitionForm(instance=competition)
        formset = None if competition.criteria_locked else CriterionFormSet(instance=competition, prefix='criteria')
    return render(request, 'judging/competition_form.html', {'form': form, 'formset': formset, 'competition': competition})


@administrator_required
@require_http_methods(['GET', 'POST'])
def competition_delete(request, pk):
    competition = get_object_or_404(Competition, pk=pk)
    if request.method == 'POST':
        try:
            with transaction.atomic():
                competition = Competition.objects.select_for_update().get(pk=pk)
                title = competition.title
                pdf_names = {competition.regulation.name, *competition.historical_data.get('files', [])}
                storage = competition.regulation.storage
                competition.delete()
                for pdf_name in pdf_names - {None, ''}:
                    transaction.on_commit(lambda name=pdf_name: storage.delete(name), robust=True)
            messages.success(request, f'Соревнование «{title}» удалено.')
            return redirect('home')
        except Competition.DoesNotExist:
            messages.info(request, 'Соревнование уже удалено.')
            return redirect('home')
        except OperationalError:
            messages.error(request, 'Соревнование сейчас изменяется. Повторите удаление.')
    return render(request, 'judging/competition_delete.html', {
        'competition': competition, 'participant_count': competition.participants.count(),
        'attempt_count': Attempt.objects.filter(participant__competition=competition).count(),
    })


@administrator_required
@require_POST
def participant_action(request, pk, participant_id):
    with transaction.atomic():
        Competition.objects.select_for_update().get(pk=pk)
        participant = get_object_or_404(Participant.objects.select_for_update(), pk=participant_id, competition_id=pk)
        action = request.POST.get('action')
        if action == 'award':
            award = request.POST.get('award_status')
            if award not in dict(Participant.AWARD_CHOICES):
                messages.error(request, 'Выберите итоговый статус из списка.')
            else:
                participant.award_status = award
                participant.save(update_fields=['award_status'])
                messages.success(request, 'Итоговый статус сохранён. Обновите публикацию, чтобы показать его в публичной таблице.')
        else:
            messages.error(request, 'Неизвестное действие.')
    return redirect('scoreboard', pk=pk)


@administrator_required
def scoreboard(request, pk):
    competition = get_object_or_404(Competition, pk=pk)
    form_class = TeamParticipantForm if competition.kind == 'team' else ParticipantForm
    manual_form = form_class(prefix='manual')
    duplicates = []
    duplicate_token = ''
    if request.method == 'POST':
        try:
            with transaction.atomic():
                Competition.objects.select_for_update().get(pk=pk)
                action = request.POST.get('action')
                if action == 'select':
                    try:
                        participant_id = int(request.POST.get('participant', ''))
                    except (TypeError, ValueError):
                        raise ValidationError('Выберите участника из списка.')
                    participant = get_object_or_404(Participant, pk=participant_id, competition=competition)
                    add_to_table(participant)
                    messages.success(request, 'Участник добавлен в таблицу.')
                    return redirect(f"{reverse('scoreboard', args=[pk])}#participant-{participant.pk}")
                elif action == 'manual':
                    manual_form = form_class(request.POST, prefix='manual')
                    if manual_form.is_valid():
                        participant = manual_form.save(commit=False)
                        participant.competition = competition
                        duplicates = [p for p in competition.participants.filter(in_table=True).order_by('pk')
                                      if normalized_name(p.full_name) == normalized_name(participant.full_name)]
                        payload = {'competition': pk, 'name': participant.full_name,
                                   'identity':str(getattr(manual_form.cleaned_data.get('person') or manual_form.cleaned_data.get('existing_team'), 'pk', '')),
                                   'members':[str(p.pk) for p in manual_form.cleaned_data.get('members', [])],
                                   'new_members':manual_form.cleaned_data.get('new_members',''),
                                   'matches': [p.pk for p in duplicates]}
                        confirmed = False
                        try:
                            confirmed = signing.loads(request.POST.get('confirm_duplicate', ''),
                                                      salt='duplicate-participant', max_age=600) == payload
                        except signing.BadSignature:
                            pass
                        if duplicates and not confirmed:
                            duplicate_token = signing.dumps(payload, salt='duplicate-participant')
                        else:
                            manual_form.attach_identity(participant, force_new=bool(duplicates))
                            participant.save()
                            add_to_table(participant)
                            messages.success(request, 'Участник создан и добавлен в таблицу.')
                            return redirect(f"{reverse('scoreboard', args=[pk])}#participant-{participant.pk}")
                else:
                    messages.error(request, 'Неизвестное действие.')
        except OperationalError:
            messages.error(request, 'Таблица сейчас изменяется. Повторите добавление участника.')
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
    criteria = list(competition.criteria.all())
    rows = ranking(competition)
    for row in rows:
        for attempt in row['attempts']:
            attempt.form_id = f'attempt-{attempt.pk}'
            attempt.score_fields = []
            for criterion in criteria:
                value = attempt.values.get(str(criterion.pk), '')
                attempt.score_fields.append({
                    'criterion': criterion, 'value': value,
                })
            attempt.display_total = attempt.total(criteria) if attempt.revision else '—'
            attempt.minutes = attempt.duration_cs // 6000 if attempt.duration_cs is not None else ''
            attempt.seconds = f'{(attempt.duration_cs % 6000) / 100:.2f}' if attempt.duration_cs is not None else ''
            attempt.display_time = format_time(attempt.duration_cs)
        row['best_time'] = format_time(row['best'].duration_cs) if row['best'] else '—'
        row['criteria_rows'] = [{
            'criterion': criterion,
            'cells': [{'attempt': attempt, 'field': attempt.score_fields[index]} for attempt in row['attempts']],
            'final': row['best'].values.get(str(criterion.pk)) if row['best'] else None,
            'final_display': Decimal(row['best'].values[str(criterion.pk)]) * (-1 if criterion.kind == 'penalty' else 1) if row['best'] else None,
            'partial': str(criterion.pk) in row['best'].partial_criteria if row['best'] else False,
        } for index, criterion in enumerate(criteria)]
    return render(request, 'judging/scoreboard.html', {
        'competition': competition, 'criteria': criteria, 'rows': rows, 'manual_form': manual_form,
        'award_choices': Participant.AWARD_CHOICES,
        'available_participants': competition.participants.filter(in_table=False),
        'duplicates': duplicates, 'duplicate_token': duplicate_token,
    })


@administrator_required
@require_http_methods(['GET', 'POST'])
def participant_delete(request, pk, participant_id):
    competition = get_object_or_404(Competition, pk=pk)
    participant = get_object_or_404(Participant, pk=participant_id, competition=competition, in_table=True)
    if request.method == 'POST' and request.POST.get('confirm_delete') == 'yes':
        try:
            with transaction.atomic():
                Competition.objects.select_for_update().get(pk=pk)
                participant = get_object_or_404(Participant, pk=participant_id, competition=competition, in_table=True)
                name = participant.full_name
                participant.delete()
            messages.success(request, f'{name}: участник и его попытки удалены. Для изменения публичных результатов обновите публикацию.')
            return redirect('scoreboard', pk=pk)
        except OperationalError:
            messages.error(request, 'Таблица сейчас изменяется. Повторите удаление.')
    return render(request, 'judging/participant_delete.html', {
        'competition': competition, 'participant': participant,
    }, status=400 if request.method == 'POST' and request.POST.get('confirm_delete') != 'yes' else 200)


@administrator_required
@require_POST
def attempt_save(request, pk, attempt_id):
    competition = get_object_or_404(Competition, pk=pk)
    get_object_or_404(Attempt, pk=attempt_id, participant__competition=competition)
    try:
        save_attempt(attempt_id, pk, request.POST, request.user)
    except ValidationError as error:
        return JsonResponse({'error': ' '.join(error.messages)}, status=400)
    except (Competition.DoesNotExist, Attempt.DoesNotExist):
        return JsonResponse({'error': 'Соревнование или попытка удалены. Обновите страницу.'}, status=404)
    except (ConflictError, OperationalError) as error:
        message = str(error) if isinstance(error, ConflictError) else 'Другой пользователь сохраняет данные. Повторите сохранение; при конфликте обновите страницу.'
        return JsonResponse({'error': message}, status=409)
    return JsonResponse({'ok': True})


@administrator_required
@require_POST
def publish(request, pk):
    get_object_or_404(Competition, pk=pk)
    try:
        publish_results(pk)
        messages.success(request, 'Результаты опубликованы. Публичная таблица обновлена.')
    except OperationalError:
        messages.error(request, 'Администратор сейчас сохраняет попытку. Повторите публикацию.')
    return redirect('scoreboard', pk=pk)
