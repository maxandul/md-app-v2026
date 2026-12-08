'use strict';
(() => {
  const section = document.querySelector('[data-mail-scan]');
  if (!section) return;
  const key = 'md-mail-reading-' + section.dataset.mailScan;
  const resume = section.querySelector('[data-resume-reading]');
  try {
    const saved = localStorage.getItem(key);
    if (saved) {
      const url = new URL(saved, location.origin);
      if (url.origin === location.origin && url.pathname === location.pathname &&
          url.searchParams.get('mail_scan') === section.dataset.mailScan && /^#mail-text-\d+$/.test(url.hash)) {
        resume.href = url.pathname + url.search + url.hash;
        resume.hidden = false;
      }
    }
    section.querySelectorAll('[data-read-through]').forEach(button => {
      button.hidden = false;
      button.addEventListener('click', () => {
        const url = new URL(location.href);
        url.searchParams.set('mail_scan', section.dataset.mailScan);
        url.hash = 'mail-text-' + button.dataset.readThrough;
        try {
          localStorage.setItem(key, url.pathname + url.search + url.hash);
          resume.href = url.pathname + url.search + url.hash;
          resume.hidden = false;
          button.textContent = 'Leseposition gemerkt';
        } catch (_) { button.textContent = 'Leseposition konnte nicht gemerkt werden'; }
      });
    });
  } catch (_) { /* Reading remains available if browser storage is disabled. */ }
})();
