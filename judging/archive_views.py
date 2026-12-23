import os
import time
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import FileResponse
from django.shortcuts import render, redirect
from django.views.decorators.http import require_POST

from .archives import export_archive, read_archive, restore_archive, backup_fingerprint, MAX_ARCHIVE
from .models import Competition, Summary
from .views import administrator_required


@administrator_required
@require_POST
def backup_export(request):
    try:
        ids = list(Competition.objects.values_list('pk',flat=True)) if request.POST.get('all') == 'yes' else [int(v) for v in request.POST.getlist('competitions')]
        return FileResponse(export_archive(ids),as_attachment=True,filename='RoboJudge-tables.zip',content_type='application/zip')
    except (ValidationError,ValueError,OSError,DatabaseError) as error:
        messages.error(request, ' '.join(error.messages) if isinstance(error,ValidationError) else 'Не удалось создать архив.')
        return redirect('tools')


def preview(data):
    found = set(str(pk) for pk in Competition.objects.filter(backup_id__in=[c['backup_id'] for c in data['competitions']]).values_list('backup_id',flat=True))
    return [{'id':c['backup_id'],'title':c['title'],'exists':c['backup_id'] in found} for c in data['competitions']]


@administrator_required
def backup_restore(request):
    data = None
    token = ''
    directory = Path(settings.BASE_DIR)/'private_imports'
    directory.mkdir(mode=0o700,exist_ok=True)
    for old in directory.glob('*.zip'):
        if old.is_file() and old.stat().st_mtime < time.time()-86400:
            old.unlink(missing_ok=True)
    if request.method == 'POST':
        try:
            if request.POST.get('token'):
                token = request.POST['token']
                signed = signing.loads(token,salt='table-restore',max_age=3600)
                if signed['session'] != request.session.session_key:
                    raise ValidationError('Предпросмотр создан в другом сеансе.')
                name = signed['file']
                if len(name)!=32 or any(c not in '0123456789abcdef' for c in name):
                    raise ValidationError('Некорректный архив.')
                path = directory/(name+'.zip')
                with path.open('rb') as source:
                    data = read_archive(source)
                    count = restore_archive(path,data,request.POST.getlist('selected'),request.user,signed['fingerprint'],request.POST.get('replace')=='yes',request.POST.getlist('summaries'))
                path.unlink(missing_ok=True)
                messages.success(request,f'Восстановлено таблиц: {count}.')
                return redirect('tools')
            upload = request.FILES.get('archive')
            if not upload or upload.size>MAX_ARCHIVE:
                raise ValidationError('Выберите ZIP до 256 МБ.')
            data = read_archive(upload)
            name = uuid4().hex
            path = directory/(name+'.zip')
            upload.seek(0)
            with path.open('xb') as output:
                for chunk in upload.chunks():
                    output.write(chunk)
            os.chmod(path,0o600)
            token = signing.dumps({'file':name,'session':request.session.session_key,'fingerprint':backup_fingerprint([c['backup_id'] for c in data['competitions']])},salt='table-restore')
        except (ValidationError,signing.BadSignature,DatabaseError,OSError,KeyError,TypeError,ValueError) as error:
            messages.error(request,' '.join(error.messages) if isinstance(error,ValidationError) else 'Не удалось восстановить архив. Загрузите его заново.')
    summary_preview = []
    if data:
        present = {str(pk) for pk in Summary.objects.filter(pk__in=[s['id'] for s in data['summaries']]).values_list('pk',flat=True)}
        summary_preview = [{'id':s['id'],'title':s['title'],'exists':s['id'] in present} for s in data['summaries']]
    return render(request,'judging/restore.html',{'preview':preview(data) if data else None,'summary_preview':summary_preview,'token':token})
