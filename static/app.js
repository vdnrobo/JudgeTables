(() => {
  const personForm = document.querySelector('.manual-participant');
  const personId = personForm?.querySelector('[name="manual-person"]');
  if (personId) {
    const last = personForm.querySelector('[name="manual-last_name"]');
    const first = personForm.querySelector('[name="manual-first_name"]');
    const suggestions = personForm.querySelector('.person-suggestions');
    const chosen = personForm.querySelector('.person-chosen');
    let timer, sequence = 0;
    function lookup() {
      personId.value = '';
      chosen.textContent = '';
      const query = `${last.value} ${first.value}`.trim();
      const current = ++sequence;
      clearTimeout(timer);
      suggestions.hidden = true;
      if (query.length < 2) return;
      timer = setTimeout(async () => {
        try {
          const response = await fetch(`${personForm.dataset.suggestUrl}?q=${encodeURIComponent(query)}`, {headers:{Accept:'application/json'}});
          if (!response.ok || current !== sequence) return;
          const data = await response.json();
          if (current !== sequence) return;
          suggestions.replaceChildren();
          for (const person of data.people) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'button secondary small';
            button.textContent = `${person.name} · ${person.id.slice(0,6)}`;
            button.addEventListener('click', () => {
              sequence++;
              personId.value = person.id;
              last.value = person.parts[0] || '';
              first.value = person.parts[1] || '';
              chosen.textContent = `Выбран: ${person.name}`;
              suggestions.hidden = true;
            });
            suggestions.appendChild(button);
          }
          suggestions.hidden = data.people.length === 0;
        } catch (_) { suggestions.hidden = true; }
      }, 200);
    }
    last.addEventListener('input',lookup);
    first.addEventListener('input',lookup);
  }
  const list = document.getElementById('criteria-list');
  function hundredths(raw) {
    const value = raw.trim().replace(',', '.');
    if (!/^\d+(\.\d{1,2})?$/.test(value)) return null;
    const [integer, fraction = ''] = value.split('.');
    const result = Number(integer) * 100 + Number(fraction.padEnd(2, '0'));
    return Number.isSafeInteger(result) && result <= 99999999999 ? result : null;
  }
  function configureEditor(editor) {
    const mode = editor.querySelector('[name$="-scoring_mode"]').value;
    editor.querySelectorAll('[data-mode-section]').forEach(section => {
      section.hidden = section.dataset.modeSection !== mode;
      section.querySelectorAll('input').forEach(input => input.disabled = section.hidden);
    });
    const points = hundredths(editor.querySelector('[name$="-points_per_repeat"]').value);
    const count = Number(editor.querySelector('[name$="-repeat_limit"]').value);
    editor.querySelector('[data-criterion-formula]').textContent = points && Number.isInteger(count) && count > 0
      ? `${(points / 100).toFixed(2)} × ${count} = ${(points * count / 100).toFixed(2)} баллов максимум`
      : 'Укажите баллы и количество — максимум рассчитается автоматически.';
  }
  function renumber() {
    list?.querySelectorAll('[data-criterion-editor]').forEach((editor, index) => {
      editor.querySelector('[data-criterion-number]').textContent = index + 1;

    });
  }
  list?.querySelectorAll('[data-criterion-editor]').forEach(configureEditor);
  document.getElementById('add-criterion')?.addEventListener('click', () => {
    const count = document.getElementById('id_criteria-TOTAL_FORMS');
    const index = Number(count.value);
    if (index >= 40) { alert('Максимум 40 критериев.'); return; }
    list.insertAdjacentHTML('beforeend', document.getElementById('criterion-template').innerHTML.replaceAll('__prefix__', index));
    count.value = index + 1;
    configureEditor(list.lastElementChild);
    renumber();
    document.getElementById(`id_criteria-${index}-name`)?.focus();
  });
  list?.addEventListener('input', event => { configureEditor(event.target.closest('[data-criterion-editor]')); });
  document.querySelector('.competition-form')?.addEventListener('submit', renumber);

  let dirty = false;
  let navigating = false;
  const controls = (form, selector) => Array.from(form.elements).filter(element => element.matches(selector));
  const statusFor = form => document.querySelector(`[data-attempt-status="${form.id}"]`);
  function updateTotal(form) {
    let total = 0, hasValue = false, invalid = false;
    controls(form, '[data-score-kind]').forEach(input => {
      if (!input.value.trim()) return;
      const value = hundredths(input.value);
      if (value === null) { invalid = true; return; }
      hasValue = true;
      total += value * (input.dataset.scoreKind === 'penalty' ? -1 : 1);
    });
    document.querySelector(`[data-total-for="${form.id}"]`).textContent = invalid ? 'Ошибка' : hasValue ? (total / 100).toFixed(2) : '—';
  }
  document.addEventListener('input', event => {
    const form = event.target.form;
    if (!form?.matches('[data-score-form]')) return;
    dirty = true;
    form.dataset.dirty = 'true';
    statusFor(form).textContent = 'Есть несохранённые изменения';
    statusFor(form).className = 'save-status unsaved';
    updateTotal(form);
  });
  document.querySelectorAll('[data-score-form]').forEach(form => {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const action = event.submitter?.value || 'draft';
      const data = new FormData(form);
      data.set('action', action);
      const status = statusFor(form);
      status.textContent = 'Сохранение…';
      status.className = 'save-status';
      const buttons = controls(form, 'button');
      buttons.forEach(button => button.disabled = true);
      try {
        const response = await fetch(form.getAttribute('action'), { method: 'POST', body: data, headers: { 'Accept': 'application/json' }, credentials: 'same-origin' });
        if (response.redirected) throw new Error('Сессия завершена. Откройте вход в другой вкладке, затем сохраните ещё раз.');
        const result = await response.json().catch(() => ({ error: 'Сохранить не удалось. Проверьте соединение и повторите.' }));
        if (!response.ok) throw new Error(result.error || 'Нет доступа к сохранению.');
        delete form.dataset.dirty;
        dirty = Boolean(document.querySelector('[data-score-form][data-dirty]'));
        if (!dirty) { navigating = true; location.reload(); return; }
        const revision = form.querySelector('[name=revision]');
        revision.value = Number(revision.value) + 1;
        const badge = document.querySelector(`[data-attempt-state="${form.id}"]`);
        badge.textContent = action === 'complete' ? 'Завершена' : 'Черновик';
        badge.className = 'badge ' + (action === 'complete' ? 'green' : 'orange');
        status.textContent = 'Сохранено. Итог обновится после сохранения остальных изменений.';
        status.className = 'save-status saved';
      } catch (error) { status.textContent = error.message; status.className = 'save-status field-error'; }
      finally { buttons.forEach(button => button.disabled = false); }
    });
  });
  document.querySelectorAll('form[data-confirm]').forEach(form => {
    form.addEventListener('submit', event => {
      if (dirty) { event.preventDefault(); alert('Сначала сохраните изменения попыток.'); return; }
      if (!confirm(form.dataset.confirm)) event.preventDefault();
    });
  });
  window.addEventListener('beforeunload', event => {
    if (dirty && !navigating) { event.preventDefault(); event.returnValue = ''; }
  });
  const resultSearch = document.querySelector('[data-result-search]');
  resultSearch?.addEventListener('input', () => {
    const query = resultSearch.value.trim().toLocaleLowerCase('ru');
    let visible = 0;
    document.querySelectorAll('[data-result-name]').forEach(header => {
      const hide = !header.dataset.resultName.toLocaleLowerCase('ru').includes(query);
      document.querySelectorAll(`[data-result-column="${header.dataset.resultColumn}"]`).forEach(cell => { cell.hidden = hide; });
      if (!hide) visible++;
    });
    document.querySelector('.result-search-empty').hidden = visible > 0;
  });
})();
