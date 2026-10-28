(function (root) {
  "use strict";

  function escape(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[character]));
  }

  function inlineMarkdown(value) {
    const text = String(value);
    const pattern = /(`+)([^`]*?)\1|\[([^\]\n]+)\]\(([^\s)]+)\)|\*\*([^*\n]+)\*\*|__([^_\n]+)__|\*([^*\n]+)\*|_([^_\n]+)_/g;
    let html = "";
    let offset = 0;
    for (const match of text.matchAll(pattern)) {
      html += escape(text.slice(offset, match.index));
      if (match[1]) {
        html += `<code>${escape(match[2])}</code>`;
      } else if (match[3]) {
        // Raw HTML and executable URL schemes never enter the DOM.
        if (/^(?:https?:\/\/|mailto:)[^\u0000-\u0020\u007f]+$/i.test(match[4])) {
          html += `<a href="${escape(match[4])}" target="_blank" rel="noopener noreferrer">${escape(match[3])}</a>`;
        } else {
          html += escape(match[0]);
        }
      } else if (match[5] || match[6]) {
        html += `<strong>${escape(match[5] || match[6])}</strong>`;
      } else {
        html += `<em>${escape(match[7] || match[8])}</em>`;
      }
      offset = match.index + match[0].length;
    }
    return html + escape(text.slice(offset));
  }

  function renderMarkdown(value) {
    const lines = String(value ?? "").replace(/\r\n?/g, "\n").split("\n");
    const blocks = [];
    const isFence = (line) => /^\s*(`{3,}|~{3,})/.test(line);
    const isList = (line) => /^\s*(?:[-+*]|\d+[.)])\s+/.test(line);
    const isRule = (line) => /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line);
    const isTableRule = (line) => /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line || "");
    const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").slice(0, 20).map((cell) => cell.trim());

    for (let index = 0; index < lines.length;) {
      const line = lines[index];
      if (!line.trim()) { index++; continue; }
      if (isFence(line)) {
        const opening = line.match(/^\s*(`{3,}|~{3,})\s*([^\s]*)/);
        const code = [];
        const closing = new RegExp(`^\\s*${opening[1][0]}{${opening[1].length},}\\s*$`);
        index++;
        while (index < lines.length && !closing.test(lines[index])) code.push(lines[index++]);
        if (index < lines.length) index++;
        const language = /^[a-z0-9_+-]{1,30}$/i.test(opening[2]) ? ` class="language-${escape(opening[2])}"` : "";
        blocks.push(`<pre><code${language}>${escape(code.join("\n"))}</code></pre>`);
        continue;
      }
      const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
      if (heading) {
        const level = Math.min(heading[1].length + 2, 6);
        blocks.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
        index++;
        continue;
      }
      if (isRule(line)) { blocks.push("<hr>"); index++; continue; }
      if (line.includes("|") && isTableRule(lines[index + 1])) {
        const headers = cells(line);
        const rows = [];
        index += 2;
        while (index < lines.length && lines[index].trim() && lines[index].includes("|")) {
          const row = cells(lines[index++]);
          rows.push(`<tr>${headers.map((_, column) => `<td>${inlineMarkdown(row[column] || "")}</td>`).join("")}</tr>`);
        }
        blocks.push(`<div class="general-table-scroll"><table><thead><tr>${headers.map((cell) => `<th scope="col">${inlineMarkdown(cell)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`);
        continue;
      }
      if (isList(line)) {
        const ordered = /^\s*\d+[.)]/.test(line);
        const tag = ordered ? "ol" : "ul";
        const start = ordered ? Number(line.match(/^\s*(\d+)/)[1]) : 1;
        const items = [];
        while (index < lines.length && isList(lines[index]) && /^\s*\d+[.)]/.test(lines[index]) === ordered) {
          let item = lines[index++].replace(/^\s*(?:[-+*]|\d+[.)])\s+/, "");
          while (index < lines.length && /^\s{2,}\S/.test(lines[index]) && !isList(lines[index]) && !isFence(lines[index])) {
            item += " " + lines[index++].trim();
          }
          items.push(`<li>${inlineMarkdown(item)}</li>`);
        }
        blocks.push(`<${tag}${ordered && start !== 1 ? ` start="${start}"` : ""}>${items.join("")}</${tag}>`);
        continue;
      }
      if (/^\s*>/.test(line)) {
        const quote = [];
        while (index < lines.length && /^\s*>/.test(lines[index])) quote.push(lines[index++].replace(/^\s*>\s?/, ""));
        blocks.push(`<blockquote>${inlineMarkdown(quote.join(" "))}</blockquote>`);
        continue;
      }
      const paragraph = [line.trim()];
      index++;
      while (index < lines.length && lines[index].trim() && !isFence(lines[index]) &&
             !/^\s{0,3}#{1,6}\s+|^\s*>/.test(lines[index]) && !isList(lines[index]) &&
             !isRule(lines[index]) && !(lines[index].includes("|") && isTableRule(lines[index + 1]))) {
        paragraph.push(lines[index++].trim());
      }
      blocks.push(`<p>${inlineMarkdown(paragraph.join(" "))}</p>`);
    }
    return blocks.join("");
  }

  function createGeneralAssistant(document, environment) {
    const ids = ["generalTab", "appContainer", "generalNewChat", "generalChatList", "generalListStatus",
      "generalRetryChats", "generalChatTitle", "generalMessages", "generalStatus", "generalForm", "generalInput", "generalSend"];
    const elements = Object.fromEntries(ids.map((id) => [id, document.getElementById(id)]));
    if (ids.some((id) => !elements[id])) return null;
    const tab = elements.generalTab;
    const shell = elements.appContainer;
    const input = elements.generalInput;
    const controllers = new Set();
    const tokenKey = "gramsevak_token";
    environment.localStorage.removeItem(tokenKey); // Discard legacy persistent credentials.
    let epoch = 0;
    let open = false;
    let historySequence = 0;
    let listSequence = 0;
    let historyController = null;
    let destroyed = false;
    let state;
    const voiceButton = document.getElementById("generalVoiceBtn");
    const voiceInput = voiceButton && environment.GramSevakVoiceInput?.createVoiceInput({
      button: voiceButton, input, environment, maxDurationMs: 300000,
      getLanguage: () => environment.currentLanguage || "en",
      beforeStart: () => environment.stopCurrentSpeech?.(),
      onStart: () => {
        status();
        environment.showToast?.("Listening for up to 300 seconds. Click Stop to finish.", "success");
      },
      onError: (message) => status(message),
    });

    function getToken() { return environment.sessionStorage.getItem(tokenKey); }
    function abortError() { const error = new Error("Request cancelled"); error.name = "AbortError"; return error; }
    function active() { return shell.classList.contains("visible") && tab.classList.contains("is-active"); }
    function current(version) { return !destroyed && epoch === version && state.token === getToken() && shell.classList.contains("visible"); }
    function chatKey(id) { return String(id); }
    function draftKey() { return state.activeId || "new"; }
    function status(message = "") {
      elements.generalStatus.textContent = message;
      elements.generalStatus.hidden = !message;
    }

    function reset(token) {
      voiceInput?.cancel();
      epoch++;
      controllers.forEach((controller) => controller.abort());
      controllers.clear();
      historyController = null;
      state = { token, chats: [], activeId: null, messages: [], drafts: new Map(), pending: null,
        mutation: null, loadingChats: false, loadingMessages: false, loaded: false,
        listError: "", historyError: false, expired: false, refreshNeeded: false,
        streamingText: "", progress: "" };
      input.value = "";
      open = false;
      status();
      render();
    }

    function sortChats() {
      state.chats.sort((left, right) => Number(right.is_pinned) - Number(left.is_pinned) ||
        (Date.parse(right.updated_at) || 0) - (Date.parse(left.updated_at) || 0) ||
        Number(right.id) - Number(left.id) || right.id.localeCompare(left.id));
    }

    function upsert(chat) {
      if (!chat || chat.id == null) return;
      const value = { ...chat, id: chatKey(chat.id) };
      state.chats = state.chats.filter((item) => item.id !== value.id);
      state.chats.push(value);
      sortChats();
    }

    function dateLabel(chat) {
      const date = new Date(chat.updated_at || chat.created_at);
      return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString(undefined, { day: "numeric", month: "short" });
    }

    function renderChats() {
      const locked = Boolean(state.mutation || state.loadingChats || state.expired || !state.token);
      elements.generalNewChat.disabled = locked;
      elements.generalRetryChats.hidden = !state.listError;
      elements.generalRetryChats.disabled = locked;
      elements.generalListStatus.textContent = state.loadingChats ? "Loading chats…" : state.listError ||
        (state.loaded && !state.chats.length ? "Your conversations will appear here." : "");
      elements.generalChatList.setAttribute("aria-busy", String(state.loadingChats));
      elements.generalChatList.innerHTML = state.chats.map((chat) => {
        const selected = chat.id === state.activeId;
        const pinned = Boolean(chat.is_pinned);
        return `<div class="general-chat-row${selected ? " is-selected" : ""}">
          <button type="button" class="general-chat-select" data-general-action="open" data-chat-id="${escape(chat.id)}" aria-current="${selected ? "true" : "false"}" title="${escape(chat.title || "New chat")}"${locked ? " disabled" : ""}>
            <span class="general-chat-name">${escape(chat.title || "New chat")}</span><span class="general-chat-date">${escape(dateLabel(chat))}</span>
          </button>
          <button type="button" class="general-chat-action${pinned ? " is-pinned" : ""}" data-general-action="pin" data-chat-id="${escape(chat.id)}" aria-label="${pinned ? "Unpin" : "Pin"} chat" aria-pressed="${pinned}" title="${pinned ? "Unpin" : "Pin"} chat"${locked ? " disabled" : ""}><span class="material-symbols-outlined" aria-hidden="true">push_pin</span></button>
          <button type="button" class="general-chat-action" data-general-action="delete" data-chat-id="${escape(chat.id)}" aria-label="Delete chat" title="Delete chat"${locked ? " disabled" : ""}><span class="material-symbols-outlined" aria-hidden="true">delete</span></button>
        </div>`;
      }).join("");
    }

    function renderMessages() {
      const chat = state.chats.find((item) => item.id === state.activeId);
      elements.generalChatTitle.textContent = chat?.title || "New conversation";
      elements.generalMessages.setAttribute("aria-busy", String(state.loadingMessages || state.mutation === "send"));
      if (state.loadingMessages) {
        elements.generalMessages.innerHTML = '<p class="general-loading">Loading conversation…</p>';
        return;
      }
      const messages = state.pending ? [...state.messages, state.pending] : state.messages;
      let html = messages.map((message) => message.role === "user" ?
        `<article class="general-message general-message-user" aria-label="You">${escape(message.content)}</article>` :
        `<article class="general-message general-message-assistant" aria-label="Web Based Assistant"><span class="general-message-label">Web Based Assistant</span><div class="general-markdown">${renderMarkdown(message.content)}</div></article>`).join("");
      if (state.streamingText) html += `<article class="general-message general-message-assistant" aria-label="Answer draft"><span class="general-message-label">Draft · checking citations…</span><div class="general-stream-draft">${escape(state.streamingText)}</div></article>`;
      if (state.mutation === "send") html += `<p class="general-loading" role="status">${escape(state.progress || "Searching the web…")}</p>`;
      if (!html) html = '<div class="general-welcome"><span class="material-symbols-outlined" aria-hidden="true">forum</span><h3>What would you like to explore?</h3><p>Ask a question, work through an idea, or start something new. Your chats are saved here for you.</p></div>';
      elements.generalMessages.innerHTML = html;
      elements.generalMessages.scrollTop = elements.generalMessages.scrollHeight;
    }

    function renderControls() {
      const locked = !state.token || state.expired || state.loadingChats || state.loadingMessages || Boolean(state.mutation) || state.historyError;
      input.disabled = locked;
      if (voiceButton) voiceButton.disabled = locked || !voiceInput;
      if (locked) voiceInput?.cancel();
      elements.generalSend.disabled = locked || !input.value.trim();
      elements.generalSend.setAttribute("aria-busy", String(state.mutation === "send"));
    }

    function render() { renderChats(); renderMessages(); renderControls(); }

    async function request(path, options = {}, controller = new environment.AbortController()) {
      const version = epoch;
      const token = state.token;
      controllers.add(controller);
      try {
        const response = await environment.fetch(`/api/general-assistant${path}`, {
          ...options,
          headers: { Authorization: `Bearer ${token}`, ...(options.body ? { "Content-Type": "application/json" } : {}) },
          cache: "no-store",
          redirect: "error",
          signal: controller.signal,
        });
        if (!current(version)) { syncSession(); throw abortError(); }
        if (response.ok && response.headers.get("content-type")?.includes("text/event-stream")) {
          return await readAnswerStream(response, version);
        }
        const body = await response.json().catch(() => ({}));
        if (!current(version)) { syncSession(); throw abortError(); }
        if (response.status === 401) {
          reset(token);
          state.expired = true;
          status("Your session has expired. Please log in again.");
          render();
          throw abortError();
        }
        if (!response.ok) {
          const error = new Error(typeof body.detail === "string" ? body.detail : "The request could not be completed. Please try again.");
          error.status = response.status;
          throw error;
        }
        return body;
      } finally {
        controllers.delete(controller);
      }
    }

    async function readAnswerStream(response, version) {
      if (!response.body?.getReader) throw new Error("Streaming is unavailable in this browser.");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let result = null;
      try {
        while (true) {
          const { value, done } = await reader.read();
          if (!current(version)) { syncSession(); throw abortError(); }
          buffer += decoder.decode(value, { stream: !done });
          let boundary;
          while ((boundary = buffer.indexOf("\n\n")) !== -1) {
            const frame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            const data = frame.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trim()).join("\n");
            if (!data) continue;
            const item = JSON.parse(data);
            if (item.type === "error") {
              const error = new Error(item.detail || "The answer stream failed. Please try again.");
              error.status = item.status;
              if (item.status === 401) {
                reset(state.token);
                state.expired = true;
                status("Your session has expired. Please log in again.");
                render();
                throw abortError();
              }
              throw error;
            }
            if (item.type === "status") state.progress = item.message;
            if (item.type === "draft") state.streamingText = item.content;
            if (item.type === "done") result = item;
            if (item.type === "status" || item.type === "draft") renderMessages();
          }
          if (done) break;
        }
        if (!result) throw new Error("The answer stream was interrupted. Reopen the chat before retrying.");
        return result;
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }
    }

    function canChange() {
      return syncSession() && !state.expired && !state.mutation && !state.loadingChats;
    }

    function saveDraft() { state.drafts.set(draftKey(), input.value); }
    function restoreDraft() { input.value = state.drafts.get(draftKey()) || ""; }

    async function loadChats() {
      if (!state.token || state.expired || state.loadingChats || state.mutation) return;
      const version = epoch;
      const sequence = ++listSequence;
      state.loadingChats = true;
      state.listError = "";
      renderChats();
      renderControls();
      try {
        const chats = await request("/chats");
        if (!current(version) || sequence !== listSequence) return;
        state.chats = chats.map((chat) => ({ ...chat, id: chatKey(chat.id) }));
        sortChats();
        state.loaded = true;
        const selected = state.chats.find((chat) => chat.id === state.activeId) || state.chats[0];
        state.loadingChats = false;
        if (selected) await selectChat(selected.id, true);
        else {
          saveDraft();
          state.activeId = null;
          state.messages = [];
          state.historyError = false;
          restoreDraft();
        }
      } catch (error) {
        if (current(version) && error.name !== "AbortError") state.listError = error.message || "Could not load chats. Please try again.";
      } finally {
        if (current(version) && sequence === listSequence) {
          state.loadingChats = false;
          render();
        }
      }
    }

    async function selectChat(id, force = false) {
      if ((!force && !canChange()) || !state.chats.some((chat) => chat.id === chatKey(id))) return;
      const version = epoch;
      const sequence = ++historySequence;
      if (historyController) historyController.abort();
      historyController = new environment.AbortController();
      saveDraft();
      state.activeId = chatKey(id);
      state.messages = [];
      state.loadingMessages = true;
      state.historyError = false;
      restoreDraft();
      status();
      render();
      try {
        const messages = await request(`/chats/${encodeURIComponent(state.activeId)}/messages`, {}, historyController);
        if (current(version) && sequence === historySequence) state.messages = messages;
      } catch (error) {
        if (current(version) && sequence === historySequence && error.name !== "AbortError") {
          state.historyError = true;
          status(`${error.message} Select the chat again to retry.`);
        }
      } finally {
        if (current(version) && sequence === historySequence) {
          state.loadingMessages = false;
          render();
        }
      }
    }

    function finishMutation(version) {
      if (!current(version)) return;
      state.mutation = null;
      render();
      if (state.refreshNeeded && active()) {
        state.refreshNeeded = false;
        loadChats();
      }
    }

    async function newChat() {
      if (!canChange()) return;
      const version = epoch;
      saveDraft();
      state.mutation = "create";
      status();
      render();
      try {
        const chat = await request("/chats", { method: "POST" });
        if (!current(version)) return;
        if (historyController) historyController.abort();
        historySequence++;
        state.loadingMessages = false;
        upsert(chat);
        state.activeId = chatKey(chat.id);
        state.messages = [];
        state.historyError = false;
        restoreDraft();
      } catch (error) {
        if (current(version) && error.name !== "AbortError") status(error.message);
      } finally {
        finishMutation(version);
        if (current(version)) input.focus();
      }
    }

    async function sendMessage() {
      if (!canChange() || state.loadingMessages || state.historyError) return;
      voiceInput?.cancel();
      const message = input.value.trim();
      if (!message) return;
      if (message.length > 8000) { status("Please keep your message within 8,000 characters."); return; }
      const version = epoch;
      state.drafts.set(draftKey(), message);
      state.mutation = "send";
      state.pending = { role: "user", content: message };
      state.streamingText = "";
      state.progress = "Searching the web…";
      input.value = "";
      status();
      render();
      try {
        if (!state.activeId) {
          const chat = await request("/chats", { method: "POST" });
          if (!current(version)) return;
          upsert(chat);
          state.activeId = chatKey(chat.id);
          state.drafts.delete("new");
          state.drafts.set(draftKey(), message);
          renderChats();
        }
        const result = await request(`/chats/${encodeURIComponent(state.activeId)}/messages`, {
          method: "POST", body: JSON.stringify({ message, language: "auto", stream: true }),
        });
        if (!current(version)) return;
        upsert(result.chat);
        state.messages.push(...result.messages);
        state.drafts.delete(draftKey());
      } catch (error) {
        if (current(version) && error.name !== "AbortError") {
          if (error.status === 409 && state.activeId) {
            try {
              const latest = await request(`/chats/${encodeURIComponent(state.activeId)}/messages`);
              if (current(version)) state.messages = latest;
            } catch (_) { /* Keep the original failure and retryable draft. */ }
          }
          if (!current(version)) return;
          if (error.status === 404) {
            state.chats = state.chats.filter((chat) => chat.id !== state.activeId);
            state.drafts.delete(draftKey());
            state.activeId = null;
            state.messages = [];
            state.drafts.set("new", message);
          }
          restoreDraft();
          status(`${error.message || "Could not send your message."} Your message is kept below so you can retry.`);
        }
      } finally {
        if (current(version)) {
          state.pending = null;
          state.streamingText = "";
          state.progress = "";
          finishMutation(version);
          input.focus();
        }
      }
    }

    async function pinChat(id) {
      if (!canChange()) return;
      const version = epoch;
      state.mutation = "pin";
      status();
      renderChats();
      renderControls();
      try {
        const chat = await request(`/chats/${encodeURIComponent(id)}/pin`, { method: "PATCH" });
        if (current(version)) upsert(chat);
      } catch (error) {
        if (current(version) && error.name !== "AbortError") status(error.message);
      } finally { finishMutation(version); }
    }

    async function deleteChat(id) {
      if (!canChange() || !environment.confirm("Delete this chat and its messages? This cannot be undone.")) return;
      const version = epoch;
      const selected = state.activeId === chatKey(id);
      state.mutation = "delete";
      status();
      renderChats();
      renderControls();
      try {
        await request(`/chats/${encodeURIComponent(id)}`, { method: "DELETE" });
        if (!current(version)) return;
        state.chats = state.chats.filter((chat) => chat.id !== chatKey(id));
        state.drafts.delete(chatKey(id));
        if (selected) {
          if (historyController) historyController.abort();
          historySequence++;
          state.activeId = null;
          state.messages = [];
          state.loadingMessages = false;
          state.historyError = false;
          restoreDraft();
        }
      } catch (error) {
        if (current(version) && error.name !== "AbortError") status(error.message);
      } finally {
        finishMutation(version);
        if (current(version) && selected && !state.activeId && state.chats[0]) await selectChat(state.chats[0].id);
      }
    }

    function syncSession() {
      if (destroyed) return false;
      const token = getToken();
      const authenticated = Boolean(token && shell.classList.contains("visible"));
      const changed = state.token !== (authenticated ? token : null);
      if (changed) reset(authenticated ? token : null);
      const nowOpen = authenticated && active();
      if (!nowOpen) voiceInput?.cancel();
      const justOpened = nowOpen && !open;
      open = nowOpen;
      if (justOpened && !state.expired) {
        if (state.mutation) state.refreshNeeded = true;
        else loadChats();
      }
      return authenticated && !changed && !state.expired;
    }

    const onSubmit = (event) => { event.preventDefault(); return sendMessage(); };
    const onInput = () => { saveDraft(); renderControls(); };
    const onKeyDown = (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); sendMessage(); }
    };
    const onChatClick = (event) => {
      const button = event.target.closest("[data-general-action]");
      if (!button || !elements.generalChatList.contains(button) || button.disabled) return;
      const { generalAction, chatId } = button.dataset;
      if (generalAction === "open") return selectChat(chatId);
      if (generalAction === "pin") return pinChat(chatId);
      if (generalAction === "delete") return deleteChat(chatId);
    };
    const onLogout = () => reset(null);
    const onStorage = (event) => { if (!event.key || event.key === tokenKey) syncSession(); };
    const onVisibility = () => {
      if (document.hidden) voiceInput?.cancel();
      else syncSession();
    };
    const onPageHide = () => voiceInput?.cancel();
    const onVoice = () => {
      if (syncSession() && !input.disabled && !voiceButton.disabled) voiceInput?.toggle();
    };
    elements.generalForm.addEventListener("submit", onSubmit);
    voiceButton?.addEventListener("click", onVoice);
    environment.addEventListener("pagehide", onPageHide);
    input.addEventListener("input", onInput);
    input.addEventListener("keydown", onKeyDown);
    elements.generalNewChat.addEventListener("click", newChat);
    elements.generalRetryChats.addEventListener("click", loadChats);
    elements.generalChatList.addEventListener("click", onChatClick);
    document.getElementById("logoutBtn")?.addEventListener("click", onLogout, true);
    environment.addEventListener("storage", onStorage);
    environment.addEventListener("focus", syncSession);
    document.addEventListener("visibilitychange", onVisibility);
    const observer = new environment.MutationObserver(syncSession);
    observer.observe(shell, { attributes: true, attributeFilter: ["class"] });
    observer.observe(tab, { attributes: true, attributeFilter: ["class"] });
    // Same-window token replacement does not emit a browser storage event.
    const sessionTimer = environment.setInterval(syncSession, 1000);
    reset(null);
    syncSession();

    return {
      syncSession,
      destroy() {
        destroyed = true;
        reset(null);
        observer.disconnect();
        environment.clearInterval(sessionTimer);
        elements.generalForm.removeEventListener("submit", onSubmit);
        voiceButton?.removeEventListener("click", onVoice);
        environment.removeEventListener("pagehide", onPageHide);
        input.removeEventListener("input", onInput);
        input.removeEventListener("keydown", onKeyDown);
        elements.generalNewChat.removeEventListener("click", newChat);
        elements.generalRetryChats.removeEventListener("click", loadChats);
        elements.generalChatList.removeEventListener("click", onChatClick);
        document.getElementById("logoutBtn")?.removeEventListener("click", onLogout, true);
        environment.removeEventListener("storage", onStorage);
        environment.removeEventListener("focus", syncSession);
        document.removeEventListener("visibilitychange", onVisibility);
      },
    };
  }

  if (typeof module !== "undefined" && module.exports) module.exports = { renderMarkdown, createGeneralAssistant };
  if (root.document) {
    const start = () => createGeneralAssistant(root.document, root);
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", start, { once: true });
    else start();
  }
})(typeof window !== "undefined" ? window : globalThis);
