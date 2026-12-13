// core/js/bv-wear.js
//
// Wearing a skin on bonk.io, and the one bonk.io login modal
// (partials/_bonk_login_modal.html). Every page that has a Wear button
// uses this; none has its own copy. Needs bv-api.js and toast.js.
//
//   BVWear.wear(url)                          // toasts the outcome
//   BVWear.wear(url, { onStatus: (text, type) => ... })   // show it yourself
//
// The JSON contract is in skins/wear_skin.py:
//   ok                          -> applied
//   401 auth="bonkverse"        -> sign in to the site
//   401 auth="bonk"             -> open the bonk.io login modal (expired token)
//   anything else               -> show `message` (too big, rate limited, ...)
//
// Spam guard (incident 2026-11-09): one wear at a time per tab, and after the
// server says to wait (429/503 with retry_after) the page waits without
// sending anything. The server enforces the same per account
// (skins/wear_skin.py); this just stops the requests from being sent.
//
// After a successful bonk.io login the wear is retried ONCE. If bonk.io still
// wants a login, we say so instead of reopening the modal: a modal that keeps
// coming back was the bug fixed in #39, and this keeps it from returning.

(function (window, document) {
  "use strict";

  var APPLIED = "Applied to your active slot.";
  function capital(text) { return text.charAt(0).toUpperCase() + text.slice(1); }
  var FAILED = "Failed to apply skin.";
  var STILL_REFUSED = "bonk.io still didn't accept the login. Please try again in a minute.";
  var IN_PROGRESS = "Still applying your last skin. Give it a second.";

  var inFlight = false;   // a wear request is waiting on the server
  var waitUntil = 0;      // Date.now() before which we don't send wears

  function secondsLeft() {
    return Math.max(0, Math.ceil((waitUntil - Date.now()) / 1000));
  }

  function waitMessage() {
    var s = secondsLeft();
    return "Wearing is paused for a moment. Try again in " + s + " second" + (s === 1 ? "" : "s") + ".";
  }

  function toast(text, type) {
    if (window.BVToast) window.BVToast.show(text, { type: type });
  }

  // ── The login modal ─────────────────────────────────────────
  var modal = null;
  var pendingSuccess = null;

  function el(id) { return document.getElementById(id); }

  function setMsg(text, kind) {
    var msg = el("bonk-login-msg");
    if (!msg) return;
    msg.textContent = text;
    msg.className = "modal-feedback" + (kind ? " " + kind : "");
  }

  // The popup says whose password Wear needs (RFC-0007 phase 3: Wear's
  // status shows on Wear itself, in one set of words).
  var DEFAULT_TITLE = "Sign in with your bonk.io password once";

  function openLogin(onSuccess, account) {
    modal = modal || el("bonk-login-modal");
    if (!modal) {
      // A page with a Wear button but no modal partial: say so plainly.
      console.error("BVWear: page is missing partials/_bonk_login_modal.html");
      return false;
    }
    pendingSuccess = onSuccess;
    setMsg("", "");
    var title = el("bonk-login-title");
    if (title) {
      title.textContent = account
        ? "To wear on " + account + ", sign in with its password once"
        : DEFAULT_TITLE;
    }
    var name = el("bonk-username");
    if (name && account && !name.value) name.value = account;
    modal.classList.add("open");
    document.body.style.overflow = "hidden";
    var first = el(account ? "bonk-password" : "bonk-username");
    if (first) first.focus();
    return true;
  }

  function closeLogin() {
    if (!modal) return;
    modal.classList.remove("open");
    document.body.style.overflow = "";
    var form = el("bonk-login-form");
    if (form) form.reset();
    pendingSuccess = null;
  }

  // ── The "not a bot" check (Cloudflare Turnstile) ────────────
  // The server asks for it in a login reply (`bot_check`: the site key) after
  // a failed try or when the site is busy (accounts/bot_check.py). Cloudflare's
  // script loads only then, and the widget sits inside the form, so its answer
  // (cf-turnstile-response) goes with the next submit. Each answer works
  // once, so the widget is reset after every try.
  var botCheckWidget = null;
  var turnstileLoading = null;

  function loadTurnstile() {
    if (window.turnstile) return Promise.resolve(window.turnstile);
    if (turnstileLoading) return turnstileLoading;
    turnstileLoading = new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      script.async = true;
      script.onload = function () { resolve(window.turnstile); };
      script.onerror = function () { turnstileLoading = null; reject(new Error("turnstile")); };
      document.head.appendChild(script);
    });
    return turnstileLoading;
  }

  function showBotCheck(siteKey) {
    var box = el("bonk-login-bot-check");
    if (!box || !siteKey) return;
    if (botCheckWidget !== null) {
      window.turnstile.reset(botCheckWidget);
      return;
    }
    loadTurnstile().then(function (turnstile) {
      if (botCheckWidget === null) {
        botCheckWidget = turnstile.render(box, { sitekey: siteKey, theme: "auto" });
      }
    }).catch(function () {
      setMsg("❌ The \"not a bot\" check couldn't load. Try again in a minute.", "error");
    });
  }

  function resetBotCheck() {
    if (botCheckWidget !== null && window.turnstile) window.turnstile.reset(botCheckWidget);
  }

  // One bonk.io login at a time: extra presses while one is in flight would
  // each send bonk.io another password (skins/login_attempts.py).
  var loginInFlight = false;

  async function submitLogin(e) {
    e.preventDefault();
    if (loginInFlight) return;
    var form = e.target;
    var url = modal.dataset.loginUrl;
    setMsg("Logging in…", "");
    loginInFlight = true;
    var res;
    try {
      res = await window.BVApi.post(url, new FormData(form));
    } finally {
      loginInFlight = false;
    }
    resetBotCheck();
    if (!res.ok || !res.json.ok) {
      setMsg("❌ " + (res.json.message || res.json.error || "Login failed"), "error");
      if (res.json.bot_check) showBotCheck(res.json.bot_check);
      return;
    }
    if (res.json.switched_to) {
      // Another of their bonk.io accounts: it's now the one in use.
      setMsg("✅ Logged in. Now using " + res.json.switched_to + ".", "success");
      document.querySelectorAll(".bv-header__account-name").forEach(function (name) {
        name.textContent = res.json.switched_to;
      });
    } else {
      setMsg("✅ Logged in!", "success");
    }
    var done = pendingSuccess;
    setTimeout(function () {
      closeLogin();
      if (done) done();
    }, 400);
  }

  function wireModal() {
    modal = el("bonk-login-modal");
    if (!modal) return;
    el("bonk-login-form").addEventListener("submit", submitLogin);
    el("bonk-login-modal-close").addEventListener("click", closeLogin);
    el("bonk-login-cancel-btn").addEventListener("click", closeLogin);
    modal.addEventListener("click", function (e) { if (e.target === modal) closeLogin(); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && modal.classList.contains("open")) closeLogin();
    });
  }

  // ── Wearing ─────────────────────────────────────────────────
  async function wear(url, opts) {
    opts = opts || {};
    var report = opts.onStatus || toast;
    if (!url) { report("This skin can't be worn.", "error"); return; }
    if (inFlight) { report(IN_PROGRESS, "error"); return; }
    if (secondsLeft() > 0) { report(waitMessage(), "error"); return; }

    inFlight = true;
    var res;
    try {
      res = await window.BVApi.post(url, opts.data || {});
    } finally {
      inFlight = false;
    }

    // 429 (this account is going too fast) or 503 (bonk.io is limiting
    // Bonkverse): remember how long to wait so repeat clicks send nothing.
    if ((res.status === 429 || res.status === 503) && res.json.retry_after) {
      waitUntil = Date.now() + res.json.retry_after * 1000;
    }
    if (res.status === 429 && res.json.error === "rate_limited") {
      report(waitMessage(), "error");
      return;
    }

    if (res.ok && res.json.ok) {
      // Worn, but bonk.io adjusts a shape that's too big, small or far out.
      if (res.json.adjusted) { report("Applied to your active slot. " + capital(res.json.adjusted), "warning"); return; }
      report(APPLIED, "success");
      return;
    }
    if (window.BVApi.needsSiteLogin(res)) { window.BVApi.goToLogin(); return; }

    if (res.status === 401 && res.json.auth === "bonk") {
      if (opts.isRetry) { report(STILL_REFUSED, "error"); return; }
      var opened = openLogin(function () {
        wear(url, { onStatus: opts.onStatus, data: opts.data, isRetry: true });
      }, typeof res.json.account === "string" ? res.json.account : null);
      if (!opened) report(FAILED, "error");
      return;
    }

    report(res.json.message || FAILED, "error");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireModal);
  } else {
    wireModal();
  }

  window.BVWear = { wear: wear, openLogin: openLogin, closeLogin: closeLogin };
})(window, document);
