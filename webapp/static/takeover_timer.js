/* After an answer that cleared an intake, the notice beside the list (#uebernahme) counts down
   (data-takeover-seconds) and then sends its form «Jetzt übernehmen» itself. Any other use of the
   page (a link or button, focus in a field, a key in a form) stops the count: the notice says
   «Angehalten.» and keeps its two buttons. Without JavaScript the notice keeps its buttons only.
   Only the first sentence of the notice is a live region; the seconds are not read out. */
(() => {
  // State of the count: {left, phase}; phase 'counting', 'stopped' or 'sent'. Events: 'tick'
  // (one second passed), 'stop' (HR does something else), 'now' (the takeover form is sent).
  function next(state, event) {
    if (state.phase !== 'counting') return state;
    if (event === 'tick') return state.left <= 1 ? {left: 0, phase: 'sent'} : {left: state.left - 1, phase: 'counting'};
    if (event === 'now') return {left: state.left, phase: 'sent'};
    if (event === 'stop') return {left: state.left, phase: 'stopped'};
    return state;
  }

  function seconds(count) {
    return count === 1 ? '1 Sekunde' : `${count} Sekunden`;
  }

  // The sentence under the title: data-takeover-countdown with «{sekunden}», or data-takeover-waiting.
  function sentence(texts, state) {
    if (state.phase === 'counting') return texts.countdown.replace('{sekunden}', seconds(state.left));
    if (state.phase === 'stopped') return `Angehalten. ${texts.waiting}`;
    return texts.waiting;
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = {next, seconds, sentence};
  if (typeof document === 'undefined') return;
  const notice = document.getElementById('uebernahme');
  if (!notice || !notice.dataset.takeoverSeconds) return;
  const form = notice.querySelector('form[data-takeover-submit]');
  const line = notice.querySelector('[data-takeover-time]');
  const texts = {countdown: notice.dataset.takeoverCountdown || '', waiting: notice.dataset.takeoverWaiting || ''};
  let state = {left: Number(notice.dataset.takeoverSeconds) || 0, phase: 'counting'};
  if (!form || !line || state.left <= 0 || !texts.countdown) return;
  let timer = null;

  function send() {
    if (form.dataset.busyActive) return;  // already on its way (busy.js)
    const button = form.querySelector('button');
    // requestSubmit lets busy.js lock the button, so the takeover cannot be sent twice.
    if (typeof form.requestSubmit === 'function') form.requestSubmit(button || undefined);
    else form.submit();
  }

  function handle(event) {
    const before = state.phase;
    state = next(state, event);
    if (state.phase === before && event !== 'tick') return;  // nothing changed
    if (state.phase !== 'counting') clearInterval(timer);
    line.textContent = sentence(texts, state);
    if (before === 'counting' && state.phase === 'sent' && event === 'tick') send();
  }

  const outside = target => !notice.contains(target);
  document.addEventListener('submit', event => handle(event.target === form ? 'now' : 'stop'), true);
  document.addEventListener('click', event => {
    const target = event.target;
    if (outside(target) && target.closest && target.closest('a, button, input, select, textarea, summary, label')) handle('stop');
  }, true);
  document.addEventListener('focusin', event => {
    const target = event.target;
    if (outside(target) && target.matches && target.matches('input, select, textarea')) handle('stop');
  });
  document.addEventListener('keydown', event => {
    const target = event.target;
    if (outside(target) && target.closest && target.closest('form')) handle('stop');
  }, true);

  line.textContent = sentence(texts, state);
  timer = setInterval(() => handle('tick'), 1000);
  // Put the title in again once the page is shown, so that screen readers announce it once.
  const title = notice.querySelector('[role="status"]');
  const content = title && title.firstElementChild;
  if (content) {
    title.removeChild(content);
    setTimeout(() => title.appendChild(content), 100);
  }
})();
