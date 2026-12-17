/* A form with data-confirm asks once before it is sent (group decisions of the SAP comparison, reopening a cycle). */
(() => {
  document.querySelectorAll('form[data-confirm]').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });
})();
