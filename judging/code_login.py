from datetime import timedelta

from django import forms
from django.contrib.auth import login
from django.contrib.auth.hashers import check_password
from django.db import OperationalError, transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .access import is_administrator
from .models import AdministratorAccess


class CodeForm(forms.Form):
    code = forms.RegexField(
        regex=r'\A[0-9]{8,12}\Z', label='Код', max_length=12,
        widget=forms.PasswordInput(attrs={'inputmode':'numeric', 'pattern':'[0-9]{8,12}', 'autocomplete':'one-time-code', 'autofocus':True}),
        error_messages={'invalid':'Введите цифровой код.', 'required':'Введите код.'},
    )


@sensitive_post_parameters('code')
@never_cache
@require_http_methods(['GET', 'POST'])
def code_login(request):
    if is_administrator(request.user):
        return redirect('home')
    form = CodeForm(request.POST if request.method == 'POST' else None)
    target = request.POST.get('next', request.GET.get('next', ''))
    status = 200
    if request.method == 'POST':
        valid = form.is_valid()
        user = None
        try:
            with transaction.atomic():
                access = AdministratorAccess.objects.select_for_update().filter(pk=1).first()
                now = timezone.now()
                if not access:
                    form.add_error(None, 'Вход пока не настроен.')
                    status = 503
                elif access.locked_until and access.locked_until > now:
                    form.add_error(None, 'Слишком много попыток. Повторите через 15 минут.')
                    status = 429
                else:
                    if not access.first_failure or now - access.first_failure >= timedelta(minutes=15):
                        access.failures = 0
                        access.first_failure = now
                        access.locked_until = None
                    if valid and check_password(form.cleaned_data['code'], access.code_hash) and access.user.is_active and (access.user.is_staff or access.user.is_superuser):
                        user = access.user
                        access.failures = 0
                        access.first_failure = None
                        access.locked_until = None
                    else:
                        access.failures += 1
                        if access.failures >= 5:
                            access.locked_until = now + timedelta(minutes=15)
                            status = 429
                        form.add_error(None, 'Неверный код.' if status != 429 else 'Слишком много попыток. Повторите через 15 минут.')
                    access.save(update_fields=['failures', 'first_failure', 'locked_until'])
            if user:
                login(request, user, backend='django.contrib.auth.backends.ModelBackend')
                if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                    target = '/'
                return redirect(target or '/')
        except OperationalError:
            form.add_error(None, 'Повторите вход через несколько секунд.')
            status = 503
    return render(request, 'registration/login.html', {'form':form, 'next':target}, status=status)
