localStorage.removeItem("gramsevak_token"); // Discard legacy persistent credentials.
/* ====================================
   GRAMSEVAK ASSISTANT - ENHANCED JS
   ==================================== */

// Language toggle is now centralized in script.js
// Only declare if not already declared by script_user.js or script.js
if (typeof activeUtterance === "undefined") activeUtterance = null;
if (typeof selectedSchemes === "undefined") selectedSchemes = [];
if (typeof currentLanguage === "undefined") currentLanguage = "en";
if (typeof selectedLanguage === "undefined") selectedLanguage = "en";
if (typeof schemeTexts === "undefined") schemeTexts = {};
if (typeof lastBotMessage === "undefined") lastBotMessage = null;

/* ----------------------------
   DETECT LANGUAGE (HINDI vs ENGLISH)
   Supports both Devanagari and Hinglish
---------------------------- */
function detectLanguage(text) {
  // Check for Devanagari script (Hindi)
  const hindiScriptRegex = /[\u0900-\u097F]/;
  if (hindiScriptRegex.test(text)) {
    return "hi";
  }

  // Check for Hinglish patterns (Roman script Hindi)
  const hinglishPatterns = [
    /\b(kya|hai|hain|main|mujhe|tumhe|usko|inhe|unhe|mera|tera|uska|apka)\b/i,
    /\b(kaise|kaisa|kaisi|kahan|kab|kitna|kitni|kitne|kaun|konsa)\b/i,
    /\b(aur|lekin|par|tab|jab|agar|to|na|nahi|bilkul|bilkuli)\b/i,
    /\b(kar|le|de|do|dena|lena|ana|jana|dena|banana|chalna)\w*\b/i,
    /\b(tha|the|thi|thaa|the|tha)\b/i,
    /\b(ta|te|ti|taa)\b/i,
    /\b(bna|skta|skti|ske|sakta|sakti|sake)\w*\b/i,
    /\b(job|card|scheme|yojana|labharthee|sarkaari|sarkari)\b/i,
  ];

  let hinglishScore = 0;
  for (let pattern of hinglishPatterns) {
    const matches = text.match(pattern);
    if (matches) {
      hinglishScore += matches.length;
    }
  }

  return hinglishScore >= 1 ? "hi" : "en";
}

/* ----------------------------
   UPDATE PLACEHOLDER AND LANGUAGE
---------------------------- */
function updateLanguagePlaceholder(text) {
  const textarea = document.getElementById("queryInput");

  if (!textarea) {
    console.warn("Query input textarea not found");
    return;
  }

  const detectedLang = detectLanguage(text);

  if (detectedLang !== currentLanguage) {
    currentLanguage = detectedLang;

    if (detectedLang === "hi") {
      textarea.placeholder = "योजनाओं के बारे में पूछें...";
    } else {
      textarea.placeholder = "Ask about grants, benefits, or tax...";
    }
  }
}

/* ----------------------------
   REMOVE DUPLICATES
---------------------------- */
function removeDuplicateLines(text) {
  const lines = text.split("\n");
  const seen = new Set();

  return lines
    .filter((line) => {
      const clean = line.trim().toLowerCase();

      if (!clean || seen.has(clean)) return false;

      seen.add(clean);
      return true;
    })
    .join("\n");
}

/* ----------------------------
   CLEAN TEXT FOR SPEECH
---------------------------- */
function cleanText(text) {
  return text
    .replace(/[\*\#\📌\💰\📋\🏷]/g, "")
    .replace(/•/g, "")
    .replace(/\n/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

/* ----------------------------
   EXTRACT PLAIN TEXT FOR SPEECH (NO EMOJIS)
---------------------------- */
function extractPlainText(htmlText) {
  let text = htmlText.replace(/<[^>]*>/g, " ");
  text = text.replace(/\s+/g, " ");
  text = text.replace(/[\*\#]/g, "");
  // Remove all emoji characters from the text
  text = text.replace(
    /[\u{1F300}-\u{1F9FF}]|[\u{2600}-\u{27BF}]|[\u{1F900}-\u{1F9FF}]|[\u{1F018}-\u{1F270}]|[\u{0023}-\u{0039}](?:\uFE0F?\u20E3)/gu,
    "",
  );
  return text.trim();
}

/* ----------------------------
   SPEAK TOGGLE - WITH HINDI SUPPORT
---------------------------- */
function toggleSpeak(button, text) {
  if (button.dataset.speechText) {
    text = button.dataset.speechText;
  }

  window.speechSynthesis.cancel();

  if (button.classList.contains("active")) {
    button.classList.remove("active");
    button.innerHTML = "🔊";
    activeUtterance = null;
    return;
  }

  document.querySelectorAll(".speak-btn.active").forEach((b) => {
    if (b !== button) {
      b.classList.remove("active");
      b.innerHTML = "🔊";
    }
  });

  try {
    const isHindi = /[\u0900-\u097F]/.test(text);
    let textToSpeak = extractPlainText(text);

    if (!textToSpeak || textToSpeak.trim().length === 0) {
      console.warn("No text to speak");
      return;
    }

    console.log("🔊 Speaking:", {
      isHindi: isHindi,
      language: isHindi ? "hi-IN" : "en-IN",
      textLength: textToSpeak.length,
      firstChars: textToSpeak.substring(0, 30),
    });

    const utterance = new SpeechSynthesisUtterance(textToSpeak);
    utterance.lang = isHindi ? "hi-IN" : "en-IN";
    utterance.rate = isHindi ? 0.85 : 1.2;
    utterance.pitch = isHindi ? 1.0 : 1.0;
    utterance.volume = 1.0;

    if (isHindi) {
      const voices = window.speechSynthesis.getVoices();
      const hindiVoice = voices.find(
        (v) => v.lang.includes("hi") || v.name.includes("Hindi"),
      );
      if (hindiVoice) {
        utterance.voice = hindiVoice;
        console.log("🎙️ Using voice:", hindiVoice.name);
      }
    }

    activeUtterance = utterance;
    button.classList.add("active");
    button.innerHTML = "⏸️";

    utterance.onend = () => {
      console.log("✅ Speech completed");
      button.classList.remove("active");
      button.innerHTML = "🔊";
      activeUtterance = null;
    };

    utterance.onerror = (e) => {
      console.error("❌ Speech error:", e.error);
      button.classList.remove("active");
      button.innerHTML = "🔊";
      activeUtterance = null;
    };

    try {
      window.speechSynthesis.speak(utterance);
      console.log("📢 Speech synthesis started");
    } catch (e) {
      console.error("❌ Failed to start speech:", e);
      button.classList.remove("active");
      button.innerHTML = "🔊";
      activeUtterance = null;
    }
  } catch (e) {
    console.error("❌ Speech synthesis error:", e);
    button.classList.remove("active");
    button.innerHTML = "🔊";
  }
}

/* ----------------------------
   LOADING SHIMMER
---------------------------- */
function showShimmer() {
  return `
        <div class="scheme-card shimmer">
            <div class="shimmer-line"></div>
            <div class="shimmer-line short"></div>
            <div class="shimmer-line"></div>
        </div>
    `;
}

/* ----------------------------
   FORMAT ANSWER (ENHANCED FOR STRUCTURED SECTIONS)
---------------------------- */
function formatAnswer(text) {
  if (!text) return "";

  text = removeDuplicateLines(text);
  schemeTexts = {};

  const schemes = text.split("---");

  let html = "";
  let schemeIndex = 0;

  schemes.forEach((s, index) => {
    if (!s.trim()) return;

    let raw = s.trim();
    schemeTexts[schemeIndex] = raw;

    const sections = parseResponseSections(raw);

    let cardContent = "";

    sections.forEach((section) => {
      if (section.type === "title" || section.type === "header") {
        cardContent += `<div class="response-header">${escapeHtml(section.content)}</div>`;
      } else if (section.type === "section") {
        cardContent += `<div class="response-section">
          <div class="section-title">${escapeHtml(section.title)}</div>
          <div class="section-content">
            ${formatSectionContent(section.content)}
          </div>
        </div>`;
      } else if (section.type === "text") {
        cardContent += `<div class="response-text">${escapeHtml(section.content)}</div>`;
      }
    });

    html += `
      <div class="scheme-card" data-scheme-index="${schemeIndex}">
        <div class="msg-header">
          <button class="speak-btn" data-read-scheme="${schemeIndex}" title="Read aloud">🔊</button>
        </div>
        <div class="msg-content">
          ${cardContent}
        </div>
      </div>`;

    schemeIndex++;
  });

  return html;
}

/* ----------------------------
   PARSE RESPONSE SECTIONS
---------------------------- */
function parseResponseSections(text) {
  const sections = [];
  const lines = text.split("\n");
  let currentSection = null;
  let currentContent = [];

  lines.forEach((line, index) => {
    const trimmed = line.trim();
    const sectionMatch = trimmed.match(/^([📌💰📋📝])\s*(.+?)(?:\s*:\s*)?$/);

    if (sectionMatch) {
      if (currentSection && currentContent.length > 0) {
        sections.push({
          type: "section",
          title: currentSection,
          content: currentContent.join("\n"),
        });
      }

      currentSection = trimmed;
      currentContent = [];
    } else if (currentSection) {
      if (trimmed.length > 0) {
        currentContent.push(trimmed);
      }
    } else if (index === 0 && trimmed.length > 0) {
      if (
        !trimmed.includes("📌") &&
        !trimmed.includes("💰") &&
        !trimmed.includes("📋") &&
        !trimmed.includes("📝")
      ) {
        sections.push({ type: "title", content: trimmed });
      }
    } else if (trimmed.length > 0 && !currentSection) {
      sections.push({ type: "text", content: trimmed });
    }
  });

  if (currentSection && currentContent.length > 0) {
    sections.push({
      type: "section",
      title: currentSection,
      content: currentContent.join("\n"),
    });
  }

  return sections;
}

/* ----------------------------
   FORMAT SECTION CONTENT
---------------------------- */
function formatSectionContent(content) {
  let html = "";
  const lines = content.split("\n");
  let inList = false;

  lines.forEach((line) => {
    const trimmed = line.trim();

    if (!trimmed) return;

    if (trimmed.match(/^[\*\-•]/)) {
      if (!inList) {
        html += '<ul class="bullet-list">';
        inList = true;
      }
      const bulletContent = trimmed.replace(/^[\*\-•]\s*/, "");
      html += `<li>${escapeHtml(bulletContent)}</li>`;
    } else {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      html += `<p class="section-paragraph">${escapeHtml(trimmed)}</p>`;
    }
  });

  if (inList) {
    html += "</ul>";
  }

  return html;
}

/* ----------------------------
   ESCAPE HTML
---------------------------- */
function escapeHtml(text) {
  const map = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  };
  return String(text ?? "").replace(/[&<>"']/g, (m) => map[m]);
}

/* ----------------------------
   SELECT SCHEME
---------------------------- */
function selectScheme(index, element) {
  element.classList.toggle("selected");

  if (selectedSchemes.includes(index)) {
    selectedSchemes = selectedSchemes.filter((i) => i !== index);
  } else {
    selectedSchemes.push(index);
  }

  showCompareButton();
}

/* ----------------------------
   COMPARE BUTTON
---------------------------- */
function showCompareButton() {
  let btn = document.getElementById("compareBtn");

  if (!btn) {
    btn = document.createElement("button");
    btn.id = "compareBtn";
    btn.innerText = "Compare";
    btn.className = "compare-btn";
    btn.onclick = compareSchemes;
    document.body.appendChild(btn);
  }

  btn.style.display = selectedSchemes.length >= 2 ? "block" : "none";
}

/* ----------------------------
   COMPARE
---------------------------- */
function compareSchemes() {
  alert("Comparison feature ready for backend integration");
}

/* ----------------------------
   ADD MESSAGE
---------------------------- */
function addMessage(text, type) {
  const chat = document.getElementById("chatBox");

  if (!chat) {
    console.warn("Chat box element not found");
    return null;
  }

  const msg = document.createElement("div");
  msg.className = "msg " + type;

  msg.textContent = String(text ?? "");
  if (type !== "bot") msg.style.whiteSpace = "pre-wrap";

  chat.appendChild(msg);
  chat.scrollTop = chat.scrollHeight;

  return msg;
}

/* ----------------------------
   AUTO-SCROLL TO BOTTOM
---------------------------- */
function autoScroll() {
  const chat = document.getElementById("chatBox");
  setTimeout(() => {
    chat.scrollTop = chat.scrollHeight;
  }, 100);
}

/* ----------------------------
   SEND QUERY (ENHANCED + AUTO-READ HINDI)
---------------------------- */
async function sendQuery() {
  console.log("📤 Send button clicked");
  const textarea = document.getElementById("queryInput");

  if (!textarea) {
    console.warn("Query input textarea not found");
    return;
  }

  const query = textarea.value.trim();

  if (!query) {
    console.log("⚠️ Query is empty");
    return;
  }

  // Use global window variables to ensure correct language is sent
  const language = window.selectedLanguage || selectedLanguage || "en";
  console.log("📝 Sending query with language:", language);
  console.log("Query text:", query);

  addMessage(query, "user");

  textarea.value = "";
  textarea.style.height = "auto";

  const botMsg = addMessage("", "bot");
  if (botMsg) botMsg.innerHTML = showShimmer(); // Static loading markup only.
  lastBotMessage = botMsg;

  autoScroll();

  try {
    const token = sessionStorage.getItem("gramsevak_token");
    if (!token) throw new Error("Please log in before asking a question.");
    const res = await fetch("/query", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      cache: "no-store",
      redirect: "error",
      body: JSON.stringify({
        query,
        language: language,
      }),
    });

    if (!res.ok) {
      throw new Error(`HTTP Error: ${res.status} ${res.statusText}`);
    }

    const data = await res.json();

    if (!data || !data.final_answer) {
      throw new Error("Invalid response from server");
    }

    console.log("✅ Response received from server");
    console.log("Final answer length:", data.final_answer.length);
    console.log("First 200 chars:", data.final_answer.substring(0, 200));

    let cleanAnswer = removeDuplicateLines(data.final_answer);
    console.log("After cleanup length:", cleanAnswer.length);

    const formattedHTML = formatAnswer(cleanAnswer);
    console.log("Formatted HTML length:", formattedHTML.length);

    if (botMsg && botMsg.innerHTML !== undefined) {
      botMsg.innerHTML = formattedHTML;
      console.log("✅ botMsg.innerHTML updated successfully");
    } else {
      console.error("❌ botMsg element not found or invalid");
    }

    autoScroll();
  } catch (err) {
    console.error("❌ Error in sendQuery:", err);
    console.error("Error stack:", err.stack);
    if (botMsg) {
      botMsg.textContent = `Error: ${err.message}`;
    }
  }
}

/* ----------------------------
   VOICE INPUT
---------------------------- */
function startVoice() {
  console.log("🎤 Voice button clicked");

  if (!window.SpeechRecognition && !window.webkitSpeechRecognition) {
    console.error("Speech Recognition not supported");
    addMessage("❌ Voice input not supported in this browser", "bot");
    return;
  }

  const recognition = new (
    window.SpeechRecognition || window.webkitSpeechRecognition
  )();

  const voiceLanguage = currentLanguage === "hi" ? "hi-IN" : "en-IN";
  recognition.lang = voiceLanguage;
  recognition.continuous = false;
  recognition.interimResults = false;

  const listeningMsg = addMessage(
    currentLanguage === "hi" ? "🎤 सुन रहा हूँ..." : "🎤 Listening...",
    "bot",
  );
  recognition.start();

  recognition.onresult = function (event) {
    const text = event.results[0][0].transcript;
    const textarea = document.getElementById("queryInput");
    if (textarea) {
      textarea.value = text;
      updateLanguagePlaceholder(text);
      textarea.focus();
    }

    if (listeningMsg && listeningMsg.parentNode) {
      listeningMsg.parentNode.removeChild(listeningMsg);
    }
  };

  recognition.onerror = function (event) {
    console.error("Voice error:", event.error);
    if (listeningMsg && listeningMsg.parentNode) {
      listeningMsg.parentNode.removeChild(listeningMsg);
    }
    const errorMsg =
      currentLanguage === "hi"
        ? "❌ वॉइस त्रुटि: " + event.error
        : "❌ Voice error: " + event.error;
    addMessage(errorMsg, "bot");
  };

  recognition.onend = function () {
    if (listeningMsg && listeningMsg.parentNode) {
      listeningMsg.parentNode.removeChild(listeningMsg);
    }
  };
}

/* ----------------------------
   CLEAR CHAT
---------------------------- */
function clearChat() {
  console.log("🗑️ Clear button clicked");
  const chatBox = document.getElementById("chatBox");

  if (chatBox) {
    chatBox.innerHTML = "";
  }

  if (activeUtterance) {
    window.speechSynthesis.cancel();
    activeUtterance = null;
  }
}

// Initialize textarea event listeners
function initializeTextarea() {
  const textarea = document.getElementById("queryInput");

  if (!textarea) {
    // Retry if textarea not found yet
    setTimeout(initializeTextarea, 100);
    return;
  }

  // Use capture phase to ensure it fires before other listeners
  textarea.addEventListener(
    "keydown",
    function (e) {
      // ENTER KEY ONLY
      if (e.key === "Enter") {
        // Regular Enter = Send Query
        if (!e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
          e.preventDefault();
          e.stopPropagation();
          e.stopImmediatePropagation();
          console.log("✓ Enter pressed - SENDING QUERY");
          if (typeof sendQuery === "function") {
            sendQuery();
          }
          return false;
        }
        // Shift+Enter = New Line (allowed)
        else if (e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
          e.stopPropagation();
          e.stopImmediatePropagation();
          e.preventDefault();
          console.log("✓ Shift+Enter pressed - adding newline");
          const cursorPos = this.selectionStart;
          const text = this.value;
          this.value = text.slice(0, cursorPos) + "\n" + text.slice(cursorPos);
          this.selectionStart = this.selectionEnd = cursorPos + 1;
          return false;
        }
      }
    },
    true, // Use capture phase for priority
  );

  // Update language on input (NOT on keydown to avoid conflicts)
  textarea.addEventListener("input", function () {
    updateLanguagePlaceholder(this.value);
  });

  // Set initial placeholder
  updateLanguagePlaceholder(textarea.value);

  // Ensure focus on textarea
  textarea.focus();

  console.log("✓ Textarea event listeners initialized (bulletproof)");
}

/* ----------------------------
   SHOW GREETING MESSAGE
---------------------------- */
function showGreetingMessage() {
  const chatBox = document.getElementById("chatBox");
  if (chatBox && chatBox.children.length === 0) {
    const greetingMessage =
      "Hello! I am GramSevak, your UK Government Scheme Assistant. How can I help you today?";

    const messageDiv = document.createElement("div");
    messageDiv.className = "message bot-message";
    messageDiv.innerHTML = `
      <div style="padding: 12px 16px; background: #f5f7fa; border-radius: 8px; border-left: 4px solid #3b5998;">
        <p style="margin: 0; color: #2c3e50; font-size: 14px; line-height: 1.5;">
          ${greetingMessage}
        </p>
      </div>
    `;
    chatBox.appendChild(messageDiv);
    chatBox.scrollTop = chatBox.scrollHeight;
  }
}

/* ----------------------------
   CHECK AVAILABLE VOICES
---------------------------- */
function checkAvailableVoices() {
  setTimeout(() => {
    const voices = window.speechSynthesis.getVoices();
    console.log("🎙️ Available TTS voices:", voices.length);
    const hindiVoices = voices.filter((v) => v.lang.includes("hi"));
    console.log("🇮🇳 Hindi voices available:", hindiVoices.length);
    if (hindiVoices.length > 0) {
      hindiVoices.forEach((v) => console.log("  ✓", v.lang, "-", v.name));
    } else {
      console.warn("  ✗ No Hindi voices found");
    }
  }, 500);
}

/* ----------------------------
   INITIALIZE ON DOM READY
---------------------------- */
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", function () {
    initializeTextarea();
    setTimeout(showGreetingMessage, 300);
    checkAvailableVoices();
  });
} else {
  initializeTextarea();
  setTimeout(showGreetingMessage, 300);
  checkAvailableVoices();
}

// Delegated listeners keep generated cards usable under script-src-attr 'none'.
if (!window.gramsevakSchemeActionsBound) {
  window.gramsevakSchemeActionsBound = true;
  document.addEventListener("click", event => {
    const read = event.target?.closest?.("[data-read-scheme]");
    const card = event.target?.closest?.("[data-scheme-index]");
    const index = Number(read ? read.dataset.readScheme : card?.dataset.schemeIndex);
    if (!Number.isInteger(index) || !Object.prototype.hasOwnProperty.call(schemeTexts, index)) return;
    if (read) {
      event.stopPropagation();
      toggleSpeak(read, schemeTexts[index]);
    } else if (card) {
      selectScheme(index, card);
    }
  });
}
