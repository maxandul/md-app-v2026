/* Long batches of the return rules run in steps: send the next step on its own. */
(() => {
  const form = document.querySelector('form[data-auto-continue]');
  if (!form) return;
  window.setTimeout(() => {
    form.querySelectorAll('button').forEach((button) => { button.disabled = true; });
    form.submit();
  }, 500);
})();
