// Inlined into ttyd's page by ttyd-index.sh (ttyd -I). The control page posts
// {rr: 'wake'} when the user switches to this terminal: refit it to the frame,
// give it keyboard focus, and reconnect if ttyd stopped at "Press ⏎ to Reconnect".
(function () {
  function waitingForEnter(term) {
    var el = term.element;
    if (!el) return false;
    for (var i = 0; i < el.children.length; i++) {
      var node = el.children[i];
      var text = node.textContent || '';
      if (text.indexOf('Press') === 0 && text.indexOf('Reconnect') !== -1 && node.style.opacity !== '0') return true;
    }
    return false;
  }

  function wake() {
    var term = window.term;
    if (!term) return;
    if (waitingForEnter(term)) {
      // A fresh load reconnects, fits and focuses by itself (tmux keeps the session).
      window.location.reload();
      return;
    }
    try { if (term.fit) term.fit(); } catch (_) {}
    term.focus();
  }

  window.addEventListener('message', function (event) {
    if (event.source !== window.parent || !event.data || event.data.rr !== 'wake') return;
    // Let the frame's new size settle before measuring.
    requestAnimationFrame(function () { setTimeout(wake, 30); });
  });
})();
