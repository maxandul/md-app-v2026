/* Long batches of the return rules and reminders run in steps: send the next step on its own.
   data-auto-continue may name the wait in milliseconds (another Outlook operation is running). */
(() => {
  const form = document.querySelector('form[data-auto-continue]');
  if (!form) return;
  window.setTimeout(() => {
    form.querySelectorAll('button').forEach((button) => { button.disabled = true; });
    form.submit();
  }, Number(form.dataset.autoContinue) || 500);
})();
