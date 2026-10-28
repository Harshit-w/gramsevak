(function (root) {
  "use strict";
  let activeController = null;

  function cancelActive() {
    if (activeController) activeController.cancel();
  }

  function createVoiceInput({ button, input, getLanguage, onStart = () => {}, onError = () => {},
                              beforeStart = () => {}, environment = root, maxDurationMs = 20000 }) {
    const duration = Number.isFinite(maxDurationMs) && maxDurationMs > 0
      ? Math.min(maxDurationMs, 300000) : 20000;
    let current = null;
    const now = () => environment.performance.now();

    function buttonState(listening) {
      const label = listening ? "Stop listening" : `Voice input (up to ${duration / 1000} seconds)`;
      button.setAttribute("aria-label", label);
      button.setAttribute("title", label);
      button.setAttribute("aria-pressed", String(listening));
      button.classList.toggle("is-listening", listening);
      const icon = button.querySelector(".material-symbols-outlined");
      if (icon) icon.textContent = listening ? "stop" : "mic";
    }

    function clearTimers(session) {
      for (const name of ["deadlineTimer", "restartTimer", "finishTimer"]) {
        environment.clearTimeout(session[name]);
        session[name] = null;
      }
    }

    function finish(session, abort = false) {
      clearTimers(session);
      if (current === session) {
        current = null;
        buttonState(false);
        if (activeController === controller) activeController = null;
      }
      if (abort && session.recognition) {
        try { session.recognition.abort(); } catch (_) { /* Already closed. */ }
      }
    }

    function stop() {
      const session = current;
      if (!session || session.stopping) return;
      session.stopping = true;
      clearTimers(session);
      buttonState(false);
      // stop() lets the recognizer deliver the final words already captured.
      // A watchdog releases state if the browser never emits its end event.
      session.finishTimer = environment.setTimeout(() => finish(session, true), 1500);
      try {
        if (session.recognition) session.recognition.stop();
        else finish(session);
      } catch (_) { finish(session, true); }
    }

    function cancel() {
      if (current) finish(current, true);
    }

    function startRecognizer(session) {
      if (current !== session || session.stopping) return;
      if (session.deadline !== null && now() >= session.deadline) { stop(); return; }
      try {
        const Recognition = environment.SpeechRecognition || environment.webkitSpeechRecognition;
        const recognition = new Recognition();
        session.recognition = recognition;
        recognition.lang = session.language;
        recognition.continuous = true;
        recognition.interimResults = true;
        recognition.maxAlternatives = 1;
        const active = () => current === session && session.recognition === recognition;

        recognition.onstart = () => {
          if (!active() || session.stopping) return;
          if (session.deadline === null) {
            session.deadline = now() + duration;
            session.deadlineTimer = environment.setTimeout(() => {
              if (current === session) stop();
            }, duration);
            onStart();
          }
          buttonState(true);
        };
        recognition.onresult = (event) => {
          if (!active()) return;
          const transcript = Array.from(event.results).map((result) => result[0]?.transcript || "").join(" ").trim();
          session.text = [session.prefix, transcript].filter(Boolean).join(" ").slice(0, 8000);
          input.value = session.text;
          input.dispatchEvent(new environment.Event("input", { bubbles: true }));
        };
        recognition.onerror = (event) => {
          if (!active()) return;
          if (session.stopping) { finish(session); return; }
          // Some browsers end recognition after a pause even in continuous mode.
          if (event.error === "no-speech") return;
          const messages = {
            "not-allowed": "Microphone permission was denied. Allow microphone access and try again.",
            "service-not-allowed": "Voice input is unavailable. Check browser microphone permissions.",
            "audio-capture": "No microphone is available. Check your microphone and try again.",
            "network": "Voice recognition lost its connection. Please try again.",
          };
          finish(session, true);
          onError(messages[event.error] || "Voice input was interrupted. Please try again.");
        };
        recognition.onend = () => {
          if (!active()) return;
          session.recognition = null;
          if (session.deadline === null && !session.stopping) {
            finish(session);
            onError("Voice input could not begin. Check microphone permissions and try again.");
            return;
          }
          if (session.stopping || (session.deadline !== null && now() >= session.deadline)) {
            finish(session);
            return;
          }
          session.prefix = session.text;
          // Restart only inside the original listening window; never extend it.
          session.restartTimer = environment.setTimeout(() => startRecognizer(session), 100);
        };
        recognition.start();
      } catch (_) {
        finish(session, true);
        onError("Could not start voice input. Check microphone permissions and try again.");
      }
    }

    function toggle() {
      if (current && !current.stopping) { stop(); return; }
      if (current) cancel();
      if (!environment.SpeechRecognition && !environment.webkitSpeechRecognition) {
        onError("Voice input is not supported in this browser. Try Chrome or Edge.");
        return;
      }
      if (activeController && activeController !== controller) activeController.cancel();
      beforeStart();
      const language = getLanguage();
      const prefix = input.value.trim();
      const session = { language: language === "hi" || language === "Hindi" ? "hi-IN" : "en-IN",
                        prefix, text: prefix, deadline: null, stopping: false, recognition: null };
      current = session;
      activeController = controller;
      buttonState(true);
      startRecognizer(session);
    }

    buttonState(false);
    const controller = { toggle, stop, cancel, get isListening() { return Boolean(current && !current.stopping); } };
    return controller;
  }

  if (typeof module !== "undefined" && module.exports) module.exports = { createVoiceInput, cancelActive };
  root.GramSevakVoiceInput = { createVoiceInput, cancelActive };
})(typeof window !== "undefined" ? window : globalThis);
