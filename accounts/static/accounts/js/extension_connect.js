/**
 * Connect page (accounts/extension.py, ADR 0029): hand the one-time code to
 * the Bonkverse extension on this browser. The extension's content script
 * on bonkverse.io listens for "bonkverse-ext:connect" and answers
 * "bonkverse-ext:connected" (or "bonkverse-ext:connect-failed"). Only this
 * page's own window is spoken to; nothing goes to another origin.
 */
(function () {
  const box = document.getElementById('ext-connect');
  if (!box) return;
  const code = box.dataset.code;
  // Off the live page once read, so it isn't left lying around. (It was in
  // the served HTML, and other scripts on this page could read it first;
  // only bonkverse.io's own scripts run here.)
  delete box.dataset.code;
  const show = (id) => {
    for (const name of ['ext-connect-waiting', 'ext-connect-done', 'ext-connect-missing']) {
      document.getElementById(name).hidden = name !== id;
    }
  };
  let answered = false;
  window.addEventListener('message', (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    const data = event.data || {};
    if (data.type === 'bonkverse-ext:connected') { answered = true; show('ext-connect-done'); }
    if (data.type === 'bonkverse-ext:connect-failed') { answered = true; show('ext-connect-missing'); }
  });
  // Said again until the extension answers, in case its content script
  // starts after this page; it uses the code once and ignores repeats.
  const say = () => window.postMessage({ type: 'bonkverse-ext:connect', code }, window.location.origin);
  say();
  const again = setInterval(() => { if (answered) clearInterval(again); else say(); }, 500);
  setTimeout(() => { clearInterval(again); if (!answered) show('ext-connect-missing'); }, 5000);
})();
