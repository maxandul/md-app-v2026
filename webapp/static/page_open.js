/* Opened via an anchor: the folded part holding the target is opened, then scrolled to.
   A message after a click stays in view, even when the page jumps to an anchor. */
(() => {
  function target(hash) {
    if (!hash || hash.length < 2) return null;
    try { return document.getElementById(decodeURIComponent(hash.slice(1))); } catch (_) { return null; }
  }
  function reveal(hash) {
    const element = target(hash);
    if (!element) return false;
    let opened = false;
    for (let node = element; node; node = node.parentElement) {
      if (node.tagName === 'DETAILS' && !node.open) { node.open = true; opened = true; }
    }
    if (opened || hash !== location.hash) element.scrollIntoView({block: 'start'});
    return true;
  }
  reveal(location.hash);
  window.addEventListener('hashchange', () => reveal(location.hash));
  // A link to an anchor that is already in the address does not change it: open the part all the same.
  document.addEventListener('click', event => {
    const link = event.target.closest && event.target.closest('a[href^="#"]');
    if (link && link.getAttribute('href') === location.hash) reveal(location.hash);
  });

  const messages = document.querySelector('.messages');
  if (!messages) return;
  requestAnimationFrame(() => {
    if (messages.classList.contains('messages--action-result')) return;  // already pinned
    const box = messages.getBoundingClientRect();
    if (box.bottom > 0 && box.top < window.innerHeight) return;
    messages.classList.add('messages--action-result');
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'button button--small'; button.textContent = 'Meldung schliessen';
    button.addEventListener('click', () => messages.remove());
    messages.append(button);
  });
})();
