"""End-to-end admin-tools check using disposable competitions only."""
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE','robojudge.settings')
os.environ['DJANGO_ALLOW_ASYNC_UNSAFE']='true'
import django
django.setup()
from judging.models import Competition, Person, Team, Summary
from playwright.sync_api import sync_playwright

url='http://127.0.0.1:8765'
code=os.environ['ROBOJUDGE_TEST_CODE']
suffix=secrets.token_hex(4)
prefix='QA-'+suffix
created=[]
person_ids=[]
team_ids=[]
summary_id=None
errors=[]
try:
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge',headless=True)
        page=browser.new_page(viewport={'width':1440,'height':1000})
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('dialog',lambda dialog:dialog.accept())
        page.goto(url+'/login/')
        page.locator('#id_code').fill(code)
        page.get_by_role('button',name='Войти',exact=True).click()
        page.wait_for_url(url+'/')
        def create(title,kind,maximum):
            page.goto(url+'/competitions/new/')
            page.locator('#id_title').fill(title)
            page.locator('#id_date').fill('2026-12-23')
            page.locator('#id_kind').select_option(kind)
            page.locator('#id_prize_threshold').fill('60')
            page.locator('#id_winner_threshold').fill('90')
            page.locator('#id_criteria-0-name').fill('Задание')
            page.locator('#id_criteria-0-score_limit').fill(str(maximum))
            if kind=='individual':
                page.locator('#id_regulation').set_input_files({'name':'rules.pdf','mimeType':'application/pdf','buffer':b'%PDF-1.4\nQA tools'})
            page.get_by_role('button',name='Сохранить',exact=True).click()
            page.wait_for_url('**/scoreboard/')
            pk=int(page.url.split('/competitions/')[1].split('/')[0]); created.append(pk)
            return Competition.objects.get(pk=pk)
        def complete(value):
            form=page.locator('[data-score-form]').first
            identity=form.get_attribute('id')
            page.locator(f'[data-score-kind][form="{identity}"]').fill(str(value))
            page.locator(f'[name=minutes][form="{identity}"]').fill('0')
            page.locator(f'[name=seconds][form="{identity}"]').fill('10')
            page.locator(f'button[value=complete][form="{identity}"]').click()
            page.wait_for_load_state('networkidle')
            page.get_by_role('button',name='Опубликовать результаты',exact=True).click()
            page.wait_for_load_state('networkidle')
            assert page.locator('.award-status').first.inner_text() == 'Победитель'
            assert page.locator('[name=award_status]').count() == 0
        first=create(prefix+' Личное','individual',100)
        page.locator('.participant-add>summary').click()
        assert page.locator('#id_manual-organization').count()==0
        surname='Автотест'+suffix
        page.locator('#id_manual-last_name').fill(surname)
        page.locator('#id_manual-first_name').fill('Иван')
        page.locator('.manual-participant>button').click()
        page.wait_for_url('**/#participant-*')
        person=first.participants.get().person; person_ids.append(person.pk)
        complete(100)
        second=create(prefix+' Команды','team',200)
        page.locator('.participant-add>summary').click()
        page.locator('#id_manual-name').fill(prefix+' Команда')
        page.locator('#id_manual-members').select_option(str(person.pk))
        page.locator('#id_manual-new_members').fill('Проверка'+suffix+' Пётр')
        page.locator('.manual-participant>button').click()
        page.wait_for_url('**/#participant-*')
        team=second.participants.get().team; team_ids.append(team.pk)
        person_ids.extend(team.members.exclude(pk=person.pk).values_list('pk',flat=True))
        complete(200)
        third=create(prefix+' Подсказки','individual',100)
        page.locator('.participant-add>summary').click()
        page.locator('#id_manual-last_name').fill(surname)
        page.locator('.person-suggestions button').first.click()
        page.locator('.manual-participant>button').click()
        page.wait_for_url('**/#participant-*')
        assert third.participants.get().person_id==person.pk
        page.goto(url+'/tools/summaries/new/')
        page.locator('#id_title').fill(prefix+' Сводка')
        page.locator(f'[name=competitions][value="{first.pk}"]').check()
        page.locator(f'[name=competitions][value="{second.pk}"]').check()
        page.get_by_role('button',name='Сохранить',exact=True).click()
        page.wait_for_url('**/tools/summaries/*/')
        summary_id=page.url.split('/summaries/')[1].split('/')[0]
        page.get_by_role('button',name='Опубликовать',exact=True).click()
        page.wait_for_load_state('networkidle')
        summary=Summary.objects.get(pk=summary_id)
        assert summary.published_data['rows'][0]['person_uuid']==str(person.pk)
        assert summary.published_data['rows'][0]['count']==2
        assert summary.published_data['rows'][0]['average']=='100.00'
        page.screenshot(path=str(ROOT/'artifacts/tools-summary-desktop.png'),full_page=True)
        visitor=browser.new_page(viewport={'width':390,'height':844})
        visitor.goto(url+f'/summaries/{summary_id}/')
        assert visitor.get_by_role('link',name='Настройки').count()==0
        assert visitor.evaluate('document.documentElement.scrollWidth <= innerWidth')
        visitor.screenshot(path=str(ROOT/'artifacts/tools-summary-mobile.png'),full_page=True)
        page.goto(url+'/tools/')
        page.locator(f'[name=competitions][value="{first.pk}"]').check()
        page.locator(f'[name=competitions][value="{second.pk}"]').check()
        with page.expect_download() as download:
            page.get_by_role('button',name='Скачать выбранные',exact=True).click()
        archive=ROOT/'artifacts/tools-smoke.zip'
        download.value.save_as(str(archive))
        page.goto(url+'/tools/restore/')
        page.locator('#archive').set_input_files(str(archive))
        page.get_by_role('button',name='Проверить архив').click()
        assert page.get_by_text('— будет заменена',exact=True).count()==3
        page.screenshot(path=str(ROOT/'artifacts/tools-restore-preview.png'),full_page=True)
        page.locator('[name=replace]').check()
        page.get_by_role('button',name='Восстановить',exact=True).click()
        page.wait_for_url(url+'/tools/')
        assert first.participants.get().person_id==person.pk
        assert second.participants.get().team_id==team.pk
        assert not errors,errors
        browser.close()
    print('Admin tools browser passed: directory suggestions, individual/team creation, common average, public mobile, selected ZIP export and confirmed restore.')
finally:
    if summary_id: Summary.objects.filter(pk=summary_id,title__startswith=prefix).delete()
    for comp in Competition.objects.filter(pk__in=created,title__startswith=prefix):
        name=comp.regulation.name
        storage=comp.regulation.storage
        comp.delete()
        if name: storage.delete(name)
    Team.objects.filter(pk__in=team_ids).delete()
    Person.objects.filter(pk__in=person_ids).delete()
