/* Public auth forms only. No provider script loads while CAPTCHA is disabled. */
(function () {
  "use strict";
  let configPromise = null;
  let scriptPromise = null;
  const authPaths = new Set(["/api/auth/login", "/api/auth/admin/login", "/api/auth/register", "/login"]);

  function securityError(message) {
    const error = new Error(message);
    error.captchaFailure = true;
    return error;
  }

  async function config() {
    if (!configPromise) {
      configPromise = (async () => {
        const response = await fetch("/api/auth/captcha-config", {cache: "no-store", redirect: "error", credentials: "omit"});
        if (!response.ok) throw securityError("The security check is temporarily unavailable. Please try again.");
        const value = await response.json();
        if (typeof value.enabled !== "boolean" || (value.enabled && (typeof value.site_key !== "string" || !value.site_key))) {
          throw securityError("The security check is temporarily unavailable. Please try again.");
        }
        return value;
      })().catch(error => {configPromise = null; throw error;});
    }
    return configPromise;
  }

  function loadProvider() {
    if (window.turnstile?.render) return Promise.resolve(window.turnstile);
    if (!scriptPromise) {
      scriptPromise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        const fail = () => {script.remove(); reject(securityError("The security check could not load. Please try again."));};
        const timer = setTimeout(fail, 15000);
        window.gramsevakCaptchaReady = () => {
          clearTimeout(timer);
          if (window.turnstile?.render) resolve(window.turnstile);
          else fail();
        };
        script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit&onload=gramsevakCaptchaReady";
        script.async = true;
        script.defer = true;
        script.onerror = () => {clearTimeout(timer); fail();};
        document.head.appendChild(script);
      }).catch(error => {scriptPromise = null; throw error;});
    }
    return scriptPromise;
  }

  async function solve(formId, action, onChallenge) {
    const settings = await config();
    if (!settings.enabled) return undefined;
    onChallenge?.();
    const form = document.getElementById(formId);
    if (!form) throw securityError("Please reopen the form and try again.");
    const container = document.createElement("div");
    container.className = "captcha-container";
    container.setAttribute("aria-label", "Security verification");
    const notice = document.createElement("p");
    notice.textContent = "Complete the security check to continue.";
    const widget = document.createElement("div");
    container.append(notice, widget);
    form.appendChild(container);
    let widgetId;
    let provider;
    let timer;
    try {
      provider = await loadProvider();
      return await new Promise((resolve, reject) => {
        const fail = () => reject(securityError("The security check expired or failed. Please try again."));
        timer = setTimeout(fail, 120000);
        widgetId = provider.render(widget, {
          sitekey: settings.site_key, action, theme: "auto", size: "flexible",
          callback: token => {
            if (typeof token === "string" && token.length > 0 && token.length <= 2048) resolve(token);
            else fail();
          },
          "error-callback": fail, "expired-callback": fail, "timeout-callback": fail,
        });
      });
    } finally {
      clearTimeout(timer);
      if (widgetId !== undefined) provider?.remove(widgetId);
      container.remove();
    }
  }

  async function submit(url, payload, {formId, action, onChallenge} = {}) {
    const destination = new URL(url, window.location.origin);
    if (destination.origin !== window.location.origin || !authPaths.has(destination.pathname)
        || !["login", "register"].includes(action)
        || (action === "register") !== destination.pathname.endsWith("/register")) {
      throw securityError("Untrusted authentication destination.");
    }
    let token = action === "register" ? await solve(formId, action, onChallenge) : undefined;
    const send = async () => {
      const response = await fetch(destination.href, {
        method: "POST", cache: "no-store", redirect: "error", credentials: "omit",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({...payload, ...(token ? {captcha_token: token} : {})}),
      });
      const data = await response.json().catch(() => ({}));
      return {response, data};
    };
    let result = await send();
    if (result.response.status === 403 && ["captcha_required", "captcha_invalid"].includes(result.data?.detail?.code)) {
      // A direct API rejection triggers one challenge, never an unbounded retry.
      configPromise = null;
      token = await solve(formId, action, onChallenge);
      if (!token) throw securityError("The security check is temporarily unavailable. Please try again.");
      result = await send();
    }
    return result;
  }

  window.GramSevakCaptcha = {submit};
})();
