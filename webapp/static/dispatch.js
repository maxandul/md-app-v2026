(() => {
  'use strict';

  document.querySelectorAll('[data-mail-preview]').forEach(button => {
    const form = button.form;
    const status = form.querySelector('[data-preview-status]');
    const result = form.querySelector('[data-preview-result]');
    const preview = async () => {
      button.disabled = true;
      result.replaceChildren();
      status.textContent = 'Vorschau wird geladen …';
      try {
        const response = await fetch(button.dataset.mailPreview, {method: 'POST', body: new FormData(form), credentials: 'same-origin'});
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Vorschau konnte nicht geladen werden.');
        const subject = document.createElement('h3');
        subject.textContent = data.subject;
        const body = document.createElement('div');
        body.innerHTML = data.body_html;
        result.append(subject, body);
        status.textContent = 'Vorschau des aktuellen Texts. Es wurde kein Outlook-Entwurf erstellt.';
      } catch (error) {
        status.textContent = error.message;
      } finally { button.disabled = false; }
    };
    button.addEventListener('click', preview);
    form.addEventListener('input', event => {
      if (['subject_template', 'body_template', 'follow_up_due_date', 'preview_manager_pn', 'preview_word_package_id'].includes(event.target.name)) {
        result.replaceChildren();
        status.textContent = 'Angaben geändert. Bitte die Vorschau aktualisieren.';
      }
    });
    if (!button.hasAttribute('data-preview-manual')) preview();
  });

  // The sample package follows the manager chosen for the preview.
  document.querySelectorAll('a[data-sample-link]').forEach((link) => {
    const select = link.closest('form') && link.closest('form').querySelector('select[name="preview_manager_pn"]');
    if (!select) return;
    const update = () => {
      const url = new URL(link.href, window.location.href);
      url.searchParams.set('beispiel', select.value);
      link.href = url.pathname + url.search;
    };
    select.addEventListener('change', update);
    update();
  });

  // One question before an action with effect outside the app (numbers in the text).
  document.querySelectorAll('button[data-confirm]').forEach((button) => {
    button.addEventListener('click', (event) => {
      if (!window.confirm(button.dataset.confirm)) event.preventDefault();
    });
  });

})();
