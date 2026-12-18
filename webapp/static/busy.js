/* Feedback while a form is sent: the clicked button is locked and says that work is going on.
   data-busy="Text" on the form or the button adds a status line; data-busy="off" leaves the form alone
   (downloads: the page does not reload). Forms sent with GET, into another window or stopped by
   another script are not touched. The lock is lifted when the page is shown again or after a while. */
(() => {
  const WAIT = 'Bitte warten …';
  const RELEASE_AFTER = 90000;
  const locked = [];

  function release() {
    while (locked.length) {
      const {form, button, label, status, timer} = locked.pop();
      clearTimeout(timer);
      delete form.dataset.busyActive;
      form.removeAttribute('aria-busy');
      if (button) {
        button.disabled = false;
        button.classList.remove('is-busy');
        if (label !== undefined) {
          if (button.tagName === 'INPUT') button.value = label; else button.textContent = label;
        }
      }
      if (status) status.remove();
    }
  }

  window.addEventListener('submit', event => {
    if (event.defaultPrevented) return;
    const form = event.target;
    const button = event.submitter || null;
    const setting = (button && button.dataset && button.dataset.busy) || form.dataset.busy || '';
    if (setting === 'off') return;
    if ((form.getAttribute('method') || 'get').toLowerCase() !== 'post') return;
    const target = form.getAttribute('target');
    if (target && target !== '_self') return;
    if (form.dataset.busyActive) { event.preventDefault(); return; }  // already on its way
    form.dataset.busyActive = 'yes';
    form.setAttribute('aria-busy', 'true');
    const entry = {form, button};
    let status = null;
    if (setting) {
      status = document.createElement('p');
      status.className = 'busy-status';
      status.setAttribute('role', 'status');
      status.setAttribute('aria-live', 'polite');
      if (button && button.parentNode && form.contains(button)) button.parentNode.insertBefore(status, button.nextSibling);
      else form.append(status);
      entry.status = status;
    }
    // Lock only after the browser has collected the form data: a disabled button would not send its value.
    setTimeout(() => {
      if (!form.dataset.busyActive) return;
      if (button) {
        entry.label = button.tagName === 'INPUT' ? button.value : button.textContent;
        button.disabled = true;
        button.classList.add('is-busy');
        if (button.tagName === 'INPUT') button.value = WAIT; else button.textContent = WAIT;
      }
      if (status) status.textContent = setting;
    }, 0);
    entry.timer = setTimeout(release, RELEASE_AFTER);
    locked.push(entry);
  });
  // Back to the page from the browser cache, or a file arrived instead of a page.
  window.addEventListener('pageshow', release);
})();
