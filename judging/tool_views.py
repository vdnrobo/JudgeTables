from collections import defaultdict

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST

from .directory import merge_people
from .models import Competition, Person, Summary, normalized_name
from .summaries import build_summary, publish_summary
from .views import administrator_required


@administrator_required
def tools(request):
    return render(request, 'judging/tools.html', {'competitions':Competition.objects.all(), 'summaries':Summary.objects.all()})


@administrator_required
def suggest_people(request):
    query = normalized_name(request.GET.get('q',''))[:200]
    people = Person.objects.filter(merged_into__isnull=True)
    if len(query)<2:
        people = people.none()
    else:
        for term in query.split():
            people = people.filter(name_key__contains=term)
    response = JsonResponse({'people':[{'id':str(p.pk), 'name':p.full_name, 'parts':p.full_name.split() if len(p.full_name.split())==2 else []} for p in people[:12]]})
    response['Cache-Control'] = 'private, no-store'
    return response


@administrator_required
def directory(request):
    if request.method == 'POST':
        try:
            ids = request.POST.getlist('people')
            if request.POST.get('confirm') != 'yes':
                raise ValidationError('Подтвердите объединение.')
            merge_people(ids)
            messages.success(request, 'Записи связаны. Для изменения сводного зачёта обновите его публикацию.')
            return redirect('directory')
        except (ValidationError, ValueError) as error:
            messages.error(request, ' '.join(error.messages) if isinstance(error,ValidationError) else 'Неверный идентификатор.')
    groups = defaultdict(list)
    for person in Person.objects.filter(merged_into__isnull=True).prefetch_related('entries__competition'):
        groups[person.name_key].append(person)
    return render(request,'judging/directory.html',{'groups':[v for v in groups.values() if len(v)>1], 'people':Person.objects.filter(merged_into__isnull=True)})


class SummaryForm(forms.ModelForm):
    competitions = forms.ModelMultipleChoiceField(label='Соревнования', queryset=Competition.objects.all(), widget=forms.CheckboxSelectMultiple)
    class Meta:
        model = Summary
        fields = ['title','competitions']


@administrator_required
def summary_edit(request, summary_id=None):
    summary = get_object_or_404(Summary, pk=summary_id) if summary_id else Summary()
    form = SummaryForm(request.POST if request.method=='POST' else None, instance=summary)
    if request.method=='POST' and form.is_valid():
        with transaction.atomic():
            if summary_id:
                Summary.objects.select_for_update().get(pk=summary_id)
            summary = form.save()
        return redirect('summary_manage', summary_id=summary.pk)
    return render(request,'judging/summary_form.html',{'form':form,'summary':summary})


@administrator_required
def summary_manage(request, summary_id):
    summary = get_object_or_404(Summary, pk=summary_id)
    data = None
    try:
        data = build_summary(summary)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    return render(request,'judging/summary.html',{'summary':summary,'data':data,'manage':True})


@administrator_required
@require_POST
def summary_publish(request, summary_id):
    get_object_or_404(Summary, pk=summary_id)
    try:
        publish_summary(summary_id)
        messages.success(request,'Сводка опубликована.')
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
    return redirect('summary_manage',summary_id=summary_id)


def summary_detail(request, summary_id):
    summary = get_object_or_404(Summary, pk=summary_id, published_at__isnull=False)
    return render(request,'judging/summary.html',{'summary':summary,'data':summary.published_data})
