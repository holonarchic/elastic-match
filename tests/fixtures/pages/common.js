// Shared by the two local form pages. ?mode= picks what happens on load and on submit (tests/test_submit.py).
const params = new URLSearchParams(location.search), mode = params.get('mode') || 'ok';
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
const el = html => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstChild; };
const later = (f, ms = 30) => setTimeout(f, ms);
window.clicks = 0;

// Every real form carries these: an invisible reCAPTCHA badge and its hidden challenge frame.
document.body.append(
  el(`<div class="grecaptcha-badge" style="position:fixed;right:0;bottom:0;pointer-events:none"><iframe width="256" height="60"
    src="https://www.recaptcha.net/recaptcha/enterprise/anchor?ar=1&size=invisible"></iframe></div>`),
  el(`<div id="bframe" style="visibility:hidden;position:absolute;top:10px;right:0"><iframe width="300" height="400"
    src="https://www.recaptcha.net/recaptcha/enterprise/bframe?hl=en"></iframe></div>`));
const showChallenge = on => { $('#bframe').style.visibility = on ? 'visible' : 'hidden'; };

// Turnstile draws its frame in a closed shadow root.
function turnstile(host, solvedAfter) {
  const box = el('<div><input type="hidden" name="cf-turnstile-response"></div>'), inner = el('<div></div>');
  inner.attachShadow({mode: 'closed'}).append(
    el('<iframe width="300" height="65" src="https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/"></iframe>'));
  box.append(inner); host.append(box);
  if (solvedAfter) later(() => { box.firstChild.value = 'token'; host.dispatchEvent(new Event('solved')); }, solvedAfter);
}

// What the submit button does in every mode; `site` supplies each site's own way of showing it.
function onSubmit(site) {
  window.clicks++;
  window.clicked && window.clicked();
  if (mode === 'invalid') return later(site.invalid);
  site.busy(true);
  const send = () => fetch('/api/submit?mode=' + mode, {method: 'POST'});
  const go = {
    ok: () => send().then(site.done), hang: send, crash: send, close: send,
    silent: () => send().then(() => site.busy(false)),
    failure: () => send().then(() => { site.busy(false); site.failure(); }),
    captcha: () => send().then(() => { site.busy(false); site.captcha(); }),
    challenge_clears: () => { showChallenge(true); later(() => { showChallenge(false); send().then(site.done); }, 250); },
    challenge_stays: () => showChallenge(true),
  };
  (go[mode] || (site.modes[mode] ? () => site.modes[mode](send) : go.ok))();
}

// A Cloudflare page in front of the form, or no form at all. &short=ids keeps three basic fields and those.
function start(drawAll) {
  const kept = ['first_name', 'email', 'resume', '_systemfield_name', '_systemfield_email', '_systemfield_resume',
    ...(params.get('short') || '').split(',')].filter(Boolean);
  const draw = window.draw = () => {
    drawAll();
    const keep = f => kept.some(id => f.dataset.fieldPath === id || f.id === id || f.querySelector(`[id="${id}"]`));
    if (params.has('short')) $$('.field-wrapper, fieldset[id], .phone-input, [data-field-path]').filter(f => !keep(f))
      .forEach(f => { f.outerHTML = ''; });
  };
  if (mode.startsWith('blocked')) {
    document.title = 'Just a moment...';
    if (mode === 'blocked_clears') later(() => { document.title = 'Developer'; draw(); }, 250);
  } else if (mode !== 'gone') draw();
}
