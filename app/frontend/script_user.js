// Configuration
var API_BASE = window.location.origin; // User auth app
var API_USER = window.location.origin; // User app (for assistant queries)
var TOKEN_KEY = "gramsevak_token";
localStorage.removeItem(TOKEN_KEY); // Discard legacy persistent credentials.
var USER_ID_KEY = "gramsevak_user_id";
var USERNAME_KEY = "gramsevak_username";
var LOADER_SEEN_KEY = "gramsevak_loader_seen";
var REMEMBERED_USER_KEY = "gramsevak_remembered_username";

// State
var currentUser = null;
if (typeof currentLanguage === "undefined") {
  currentLanguage = "en";
}
var savedDocuments = [];
var personalDocuments = [];
var libraryDocuments = [];
var selectedPersonalDocument = null;
var activePersonalChatId = null;
var chatHistory = [];
var authMonitorIntervalId = null;
var authVerificationRetryAt = 0;
var authVerificationRetryTimerId = null;
var voiceInputControllers = new Map();

function userRetryDelayMs(response) {
  const seconds = Number(response?.headers?.get("Retry-After"));
  return Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds * 1000, 86400000) : 5000;
}

// Keep credentials out of URLs and attach them only to our own API origin.
async function userApiFetch(path, options = {}, token = sessionStorage.getItem(TOKEN_KEY)) {
  if (!token) throw new Error("Please log in again.");
  const url = new URL(path, window.location.origin);
  if (url.origin !== window.location.origin) throw new Error("Untrusted API origin.");
  const headers = new Headers(options.headers || {});
  headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(url.href, { ...options, headers, cache: "no-store", redirect: "error" });
  if (sessionStorage.getItem(TOKEN_KEY) !== token) throw new Error("Your session changed. Please try again.");
  if (response.status === 401 && sessionStorage.getItem(TOKEN_KEY) === token) clearAuth();
  if (response.status === 429) showToast(`Too many requests. Please try again in ${Math.ceil(userRetryDelayMs(response) / 1000)} seconds.`, "error");
  return response;
}

async function fetchUserDocument(path, filename, openInTab = false) {
  // Reserve the tab during the click, before awaiting the authenticated download.
  const preview = openInTab ? window.open("about:blank", "_blank") : null;
  if (preview) preview.opener = null;
  try {
    const response = await userApiFetch(path);
    if (!response.ok) throw new Error("Unable to download this document. Please log in again or check your access.");
    const blob = await response.blob();
    const blobUrl = URL.createObjectURL(blob);
    // Never navigate our origin to an uploaded HTML or SVG document.
    const safeToPreview = /^(application\/pdf|text\/plain)(?:;|$)/i.test(blob.type);
    if (preview && !preview.closed && safeToPreview) {
      preview.location.replace(blobUrl);
    } else {
      if (preview && !preview.closed) preview.close();
      const link = document.createElement("a");
      link.href = blobUrl;
      link.download = filename || "document";
      document.body.appendChild(link);
      link.click();
      link.remove();
    }
    // Allow the browser time to consume the blob before releasing it.
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
  } catch (error) {
    if (preview && !preview.closed) preview.close();
    showToast(error.message || "Download failed", "error");
  }
}

// Loader & Carousel State
var currentSlide = 0;
var carouselTimer = null;
var loaderStartTime = Date.now();
var usernameDebounceTimer = null;
var isUsernameAvailable = false;

// Initialize app
document.addEventListener("DOMContentLoaded", function () {
  checkAuthStatus();
  setupEventListeners();
  initCarousel();
});

// ========================================================
// GLOBAL LOADER DISMISSAL
// ========================================================

function showGlobalLoader() {
  const loader = document.getElementById("globalLoader");
  if (!loader) return;

  loaderStartTime = Date.now();
  loader.style.display = "flex";
  void loader.offsetWidth; // force repaint
  loader.classList.remove("fade-out");
}

function hideGlobalLoader(instant = false) {
  const loader = document.getElementById("globalLoader");
  if (!loader) return;

  sessionStorage.setItem(LOADER_SEEN_KEY, "true");

  if (instant) {
    loader.classList.add("fade-out");
    loader.style.display = "none";
    return;
  }

  const elapsed = Date.now() - loaderStartTime;
  const remaining = Math.max(0, 200 - elapsed);

  setTimeout(() => {
    loader.classList.add("fade-out");
    setTimeout(() => {
      loader.style.display = "none";
    }, 250);
  }, remaining);
}

// Check if user is already logged in
function checkAuthStatus() {
  if (sessionStorage.getItem(LOADER_SEEN_KEY)) {
    hideGlobalLoader(true);
  }

  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) {
    verifyToken(token)
      .then((valid) => {
        if (valid === true) {
          showApp(localStorage.getItem(USERNAME_KEY));
        } else if (valid === false) {
          clearAuth();
        } else {
          clearTimeout(authVerificationRetryTimerId);
          authVerificationRetryTimerId = setTimeout(checkAuthStatus, Math.max(1000, authVerificationRetryAt - Date.now()));
        }
      })
      .catch((err) => {
        console.error("Auth verification failed:", err);
        showToast("Session verification is temporarily unavailable. Please try again.", "error");
      })
      .finally(() => {
        // ALWAYS dismiss the loader, no matter what happens
        hideGlobalLoader();
      });
  } else {
    hideGlobalLoader();
  }
}

// Verify token with backend
async function verifyToken(token) {
  if (Date.now() < authVerificationRetryAt) return null;
  try {
    const response = await userApiFetch(`${API_BASE}/api/auth/me`, {}, token);
    if (!response.ok && response.status !== 401 && response.status !== 403) {
      authVerificationRetryAt = Date.now() + userRetryDelayMs(response);
      return null;
    }
    authVerificationRetryAt = 0;
    return response.ok;
  } catch (error) {
    console.error("Token verification failed:", error);
    authVerificationRetryAt = Date.now() + 5000;
    return null;
  }
}

// Setup all event listeners
function setupEventListeners() {
  const loginForm = document.getElementById("loginFormElement");
  if (loginForm) loginForm.addEventListener("submit", handleLogin);

  const signupForm = document.getElementById("signupFormElement");
  if (signupForm) signupForm.addEventListener("submit", handleSignup);

  const tabLogin = document.getElementById("tabLoginBtn");
  if (tabLogin) tabLogin.addEventListener("click", showLoginForm);

  const tabReg = document.getElementById("tabRegisterBtn");
  if (tabReg) tabReg.addEventListener("click", showRegisterForm);

  document.querySelectorAll("[data-auth-view]").forEach(link => {
    link.addEventListener("click", event => {
      event.preventDefault();
      if (link.dataset.authView === "register") showRegisterForm();
      else if (link.dataset.authView === "login") showLoginForm();
    });
  });
  document.querySelectorAll("[data-peek]").forEach(button => {
    button.addEventListener("click", () => togglePeek(button.dataset.peek, button));
  });
  document.querySelectorAll("[data-slide]").forEach(dot => {
    dot.addEventListener("click", () => switchSlide(Number(dot.dataset.slide)));
  });
  document.getElementById("forgotPasswordLink")?.addEventListener("click", handleForgotPassword);
  document.getElementById("uploadArchiveButton")?.addEventListener("click", () => {
    document.getElementById("userFileUpload")?.click();
  });

  const regUserField = document.getElementById("regUsername");
  if (regUserField) {
    regUserField.addEventListener("input", handleUsernameInput);
  }

  const rememberedUser = localStorage.getItem(REMEMBERED_USER_KEY);
  const loginUserInput = document.getElementById("loginUsername");
  const rememberCheckbox = document.getElementById("rememberMe");
  if (rememberedUser && loginUserInput) {
    loginUserInput.value = rememberedUser;
    if (rememberCheckbox) rememberCheckbox.checked = true;
  }

  document.querySelectorAll(".nav-button").forEach((btn) => {
    btn.addEventListener("click", handleNavClick);
  });

  const uploadTriggerBtn = document.getElementById("personalDocumentUploadButton");
  if (uploadTriggerBtn) {
    uploadTriggerBtn.addEventListener("click", () => {
      const fileInput = document.getElementById("personalDocumentUpload");
      if (fileInput) fileInput.click();
    });
  }

  const newChatBtn = document.getElementById("newPersonalChatButton");
  if (newChatBtn) newChatBtn.addEventListener("click", createNewPersonalChat);

  const userUpload = document.getElementById("userFileUpload");
  if (userUpload) userUpload.addEventListener("change", handleUserFileUpload);

  const personalUpload = document.getElementById("personalDocumentUpload");
  if (personalUpload) personalUpload.addEventListener("change", handlePersonalDocumentUpload);

  const queryForm = document.getElementById("personalDocumentQueryForm");
  if (queryForm) queryForm.addEventListener("submit", askPersonalDocument);

  const queryInput = document.getElementById("personalDocumentQuery");
  if (queryInput) {
    queryInput.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        if (queryForm) queryForm.requestSubmit();
      }
    });
  }

  const sendBtn = document.getElementById("sendBtn");
  if (sendBtn) sendBtn.addEventListener("click", sendQuery);

  const clearChatBtn = document.getElementById("clearChatBtn");
  if (clearChatBtn) clearChatBtn.addEventListener("click", clearChat);

  const assistantQueryInput = document.getElementById("queryInput");
  if (assistantQueryInput) {
    assistantQueryInput.addEventListener("input", function () {
      this.style.height = "auto";
      this.style.height = Math.min(this.scrollHeight, 140) + "px";
    });
    assistantQueryInput.addEventListener("keypress", function (e) {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendQuery();
      }
    });
  }

  const langToggle = document.getElementById("languageToggle");
  if (langToggle) langToggle.addEventListener("click", toggleLanguage);

  const voiceBtn = document.getElementById("voiceBtn");
  if (voiceBtn) voiceBtn.addEventListener("click", startVoice);
  document.getElementById("personalVoiceBtn")?.addEventListener("click", startPersonalVoice);
  window.addEventListener("pagehide", cancelVoiceInput);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) cancelVoiceInput();
  });

  const libSearch = document.getElementById("librarySearch");
  if (libSearch) libSearch.addEventListener("input", filterLibrary);

  document.querySelectorAll(".filter-chip").forEach((chip) => {
    chip.addEventListener("click", handleFilterClick);
  });

  const logoutBtn = document.getElementById("logoutBtn");
  if (logoutBtn) logoutBtn.addEventListener("click", handleLogout);
}

// ========================================================
// CAROUSEL LOGIC
// ========================================================

function initCarousel() {
  resetCarouselTimer();
}

function resetCarouselTimer() {
  if (carouselTimer) clearInterval(carouselTimer);
  carouselTimer = setInterval(() => {
    const slides = document.querySelectorAll(".carousel-slide");
    if (slides.length > 0) {
      switchSlide((currentSlide + 1) % slides.length);
    }
  }, 6000);
}

function switchSlide(index) {
  const slides = document.querySelectorAll(".carousel-slide");
  const captions = document.querySelectorAll(".caption-slide");
  const dots = document.querySelectorAll(".carousel-indicators .dot");
  if (!slides.length) return;

  resetCarouselTimer();

  slides[currentSlide]?.classList.remove("active");
  captions[currentSlide]?.classList.remove("active");
  dots[currentSlide]?.classList.remove("active");

  currentSlide = (index + slides.length) % slides.length;

  slides[currentSlide]?.classList.add("active");
  captions[currentSlide]?.classList.add("active");
  dots[currentSlide]?.classList.add("active");
}

function showLoginForm() {
  const loginForm = document.getElementById("loginFormElement");
  const regForm = document.getElementById("signupFormElement");
  const tabLogin = document.getElementById("tabLoginBtn");
  const tabReg = document.getElementById("tabRegisterBtn");
  const usernameInput = document.getElementById("loginUsername");
  const rememberBox = document.getElementById("rememberMe");

  if (tabLogin) tabLogin.classList.add("active");
  if (tabReg) tabReg.classList.remove("active");

  // Pre-fill remembered username
  const remembered = localStorage.getItem(REMEMBERED_USER_KEY);
  if (remembered && usernameInput) {
    usernameInput.value = remembered;
    if (rememberBox) rememberBox.checked = true;
  }

  requestAnimationFrame(() => {
    if (regForm) {
      regForm.classList.remove("form-active");
      regForm.classList.add("form-hidden");
    }
    if (loginForm) {
      loginForm.classList.remove("form-hidden");
      loginForm.classList.add("form-active");
    }
  });
}

function showRegisterForm() {
  const loginForm = document.getElementById("loginFormElement");
  const regForm = document.getElementById("signupFormElement");
  const tabLogin = document.getElementById("tabLoginBtn");
  const tabReg = document.getElementById("tabRegisterBtn");

  if (tabReg) tabReg.classList.add("active");
  if (tabLogin) tabLogin.classList.remove("active");

  requestAnimationFrame(() => {
    if (loginForm) {
      loginForm.classList.remove("form-active");
      loginForm.classList.add("form-hidden");
    }
    if (regForm) {
      regForm.classList.remove("form-hidden");
      regForm.classList.add("form-active");
    }
  });
}

function handleUsernameInput(e) {
  const username = e.target.value.trim();
  const feedbackEl = document.getElementById("usernameCheckResult");
  const parentField = e.target.closest(".input-field");

  clearTimeout(usernameDebounceTimer);
  if (!feedbackEl) return;

  if (!username) {
    feedbackEl.textContent = "";
    feedbackEl.className = "username-feedback";
    parentField?.classList.remove("is-valid", "is-invalid");
    isUsernameAvailable = false;
    return;
  }

  if (username.length < 3) {
    feedbackEl.textContent = "Must be at least 3 characters";
    feedbackEl.className = "username-feedback taken";
    parentField?.classList.remove("is-valid");
    parentField?.classList.add("is-invalid");
    isUsernameAvailable = false;
    return;
  }

  feedbackEl.textContent = "Checking availability...";
  feedbackEl.className = "username-feedback loading";

  usernameDebounceTimer = setTimeout(async () => {
    try {
      const response = await fetch(`${API_BASE}/api/auth/check-username/${encodeURIComponent(username)}`);
      if (!response.ok) return;

      const data = await response.json();
      if (data.exists) {
        feedbackEl.textContent = "✕ Username is already taken";
        feedbackEl.className = "username-feedback taken";
        parentField?.classList.remove("is-valid");
        parentField?.classList.add("is-invalid");
        isUsernameAvailable = false;
      } else {
        feedbackEl.textContent = "✓ Username is available";
        feedbackEl.className = "username-feedback available";
        parentField?.classList.remove("is-invalid");
        parentField?.classList.add("is-valid");
        isUsernameAvailable = true;
      }
    } catch (err) {
      console.error("Username check error:", err);
      feedbackEl.textContent = "";
    }
  }, 400);
}

function togglePeek(fieldId, btn) {
  const input = document.getElementById(fieldId);
  const icon = btn.querySelector(".material-symbols-outlined");
  if (!input) return;
  if (input.type === "password") {
    input.type = "text";
    if (icon) icon.textContent = "visibility_off";
  } else {
    input.type = "password";
    if (icon) icon.textContent = "visibility";
  }
}

// ========================================================
// AUTHENTICATION
// ========================================================

async function handleLogin(e) {
  e.preventDefault();
  const usernameInput = document.getElementById("loginUsername");
  const passwordInput = document.getElementById("loginPassword");
  const rememberBox = document.getElementById("rememberMe");
  const loginBtn = document.getElementById("loginSubmitBtn");
  if (!usernameInput || !passwordInput) return;

  const username = usernameInput.value.trim();
  const password = passwordInput.value;

  showGlobalLoader();
  if (loginBtn) loginBtn.disabled = true;

  try {
    const submission = window.GramSevakCaptcha ? await window.GramSevakCaptcha.submit(
      `${API_BASE}/api/auth/login`, {username, password},
      {formId: "loginFormElement", action: "login", onChallenge: () => hideGlobalLoader(true)}
    ) : {response: await fetch(`${API_BASE}/api/auth/login`, {
      method: "POST",
      cache: "no-store",
      redirect: "error",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    })};
    const response = submission.response;

    if (response.ok) {
      const data = submission.data || await response.json();
      sessionStorage.setItem(TOKEN_KEY, data.access_token);
      localStorage.setItem(USER_ID_KEY, data.user_id);
      localStorage.setItem(USERNAME_KEY, username);

      // Handle Remember Me persistence
      if (rememberBox && rememberBox.checked) {
        localStorage.setItem(REMEMBERED_USER_KEY, username);
      } else {
        localStorage.removeItem(REMEMBERED_USER_KEY);
      }

      showApp(username);
      showToast("Login successful!", "success");
      hideGlobalLoader();
    } else {
      const error = submission.data || await response.json().catch(() => ({}));
      showToast(typeof error.detail === "string" ? error.detail : (error.detail?.message || "Login failed"), "error");
      hideGlobalLoader(true);
    }
  } catch (error) {
    console.error("Login error:", error);
    showToast(error.captchaFailure ? error.message : "Connection error", "error");
    hideGlobalLoader(true);
  } finally {
    if (loginBtn) loginBtn.disabled = false;
  }
}

async function handleSignup(e) {
  e.preventDefault(); // <-- Move this to line 1 of the function
  if (!isUsernameAvailable) {
    showToast("Please choose an available username.", "error");
    return;
  }

  const usernameEl = document.getElementById("regUsername");
  const emailEl = document.getElementById("regEmail");
  const passwordEl = document.getElementById("regPassword");
  const retypeEl = document.getElementById("regRetypePassword");

  if (!usernameEl || !passwordEl || !retypeEl) return;

  const username = usernameEl.value.trim();
  const email = emailEl ? emailEl.value.trim() : null;
  const password = passwordEl.value;
  const retypePassword = retypeEl.value;

  if (password !== retypePassword) {
    showToast("Passwords do not match.", "error");
    return;
  }

  const submitBtn = document.getElementById("registerSubmitBtn");
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.querySelector("span").textContent = "Creating Account...";
  }

  try {
    const submission = window.GramSevakCaptcha ? await window.GramSevakCaptcha.submit(
      `${API_BASE}/api/auth/register`, {username, email: email || null, password},
      {formId: "signupFormElement", action: "register"}
    ) : {response: await fetch(`${API_BASE}/api/auth/register`, {
      method: "POST",
      cache: "no-store",
      redirect: "error",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username,
        email: email || null,
        password,
      }),
    })};
    const response = submission.response;

    if (response.ok) {
      showToast("Account created successfully! Please log in.", "success");
      const signupForm = document.getElementById("signupFormElement");
      if (signupForm) signupForm.reset();

      const loginUserInput = document.getElementById("loginUsername");
      if (loginUserInput) loginUserInput.value = username;

      showLoginForm();
    } else {
      const error = submission.data || await response.json().catch(() => ({}));
      showToast(typeof error.detail === "string" ? error.detail : (error.detail?.message || "Registration failed. Try again."), "error");
    }
  } catch (err) {
    console.error("Signup network error:", err);
    showToast(err.captchaFailure ? err.message : "Connection error. Please try again.", "error");
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.querySelector("span").textContent = "Create Account";
    }
  }
}

function handleForgotPassword(e) {
  if (e) e.preventDefault();
  showToast("Contact your local GramSevak administrator to reset credentials.", "info");
}

function showApp(username) {
  clearTimeout(authVerificationRetryTimerId);
  authVerificationRetryTimerId = null;
  authVerificationRetryAt = 0;
  currentUser = username;
  const authBox = document.getElementById("authContainer");
  if (authBox) authBox.classList.add("hidden");

  const appBox = document.getElementById("appContainer");
  if (appBox) appBox.classList.add("visible");

  const userDisplay = document.getElementById("usernameDisplay");
  if (userDisplay) userDisplay.textContent = username;

  loadLibrary();
  loadSavedDocuments();
  loadPersonalChats().then(async () => {
    if (!activePersonalChatId) {
      await createNewPersonalChat();
      return;
    }
    await loadPersonalDocuments();
    await loadPersonalDocumentHistory();
  });
  startAuthMonitor();
}

async function handleLogout() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const request = userApiFetch(`${API_BASE}/api/auth/logout`, { method: "POST", keepalive: true, signal: controller.signal });
    clearAuth();
    await request;
  } catch (error) {
    // Local sign-out must remain available if the server is unreachable.
  } finally {
    clearTimeout(timeout);
    clearAuth();
    location.reload();
  }
}

function clearAuth() {
  cancelVoiceInput();
  stopCurrentSpeech();
  clearTimeout(authVerificationRetryTimerId);
  authVerificationRetryTimerId = null;
  authVerificationRetryAt = 0;
  if (authMonitorIntervalId) {
    clearInterval(authMonitorIntervalId);
    authMonitorIntervalId = null;
  }
  sessionStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_ID_KEY);
  localStorage.removeItem(USERNAME_KEY);
  currentUser = null;
  savedDocuments = [];
  personalDocuments = [];
  libraryDocuments = [];
  selectedPersonalDocument = null;
  activePersonalChatId = null;
  chatHistory = [];
  sessionStorage.removeItem("gramsevak_active_doc");
  for (const id of ["savedDocumentsList", "personalDocumentsList", "personalChatList", "personalDocumentChatBox", "chatBox", "libraryDocumentsList"]) {
    const container = document.getElementById(id);
    if (container) container.textContent = "";
  }
  updateSelectedDocBanner(null);

  const authBox = document.getElementById("authContainer");
  if (authBox) authBox.classList.remove("hidden");

  const appBox = document.getElementById("appContainer");
  if (appBox) appBox.classList.remove("visible");
}

function startAuthMonitor() {
  if (authMonitorIntervalId) {
    clearInterval(authMonitorIntervalId);
  }

  authMonitorIntervalId = setInterval(async function () {
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (!token) {
      clearAuth();
      return;
    }

    const isValid = await verifyToken(token);
    if (isValid === false) {
      clearAuth();
      showToast("Your account was deactivated. Please contact admin.", "error");
      showLoginForm();
    }
  }, 10000);
}

function handleNavClick(e) {
  const tabName = e.currentTarget.dataset.tab;
  switchTab(tabName);
}

function switchTab(tabName) {
  cancelVoiceInput();
  if (tabName !== "assistant") stopCurrentSpeech();
  document.querySelectorAll(".tab-section").forEach((tab) => {
    tab.classList.remove("is-active");
  });

  document.querySelectorAll(".nav-button").forEach((btn) => {
    btn.classList.remove("is-active");
  });

  const tab = document.getElementById(tabName + "Tab");
  if (tab) tab.classList.add("is-active");

  const navBtn = document.querySelector(`[data-tab="${tabName}"]`);
  if (navBtn) navBtn.classList.add("is-active");
}

// ========================================================
// DASHBOARD & DOCUMENT UPLOADS
// ========================================================

async function handleUserFileUpload(e) {
  const files = e.target.files;
  if (!files.length) return;


  for (const file of files) {
    const formData = new FormData();
    formData.append("file", file);

    try {
      const response = await userApiFetch(
        `${API_BASE}/api/documents/upload`,
        {
          method: "POST",
          body: formData,
        }
      );

      if (response.ok) {
        showToast(`${file.name} uploaded successfully`, "success");
        await loadSavedDocuments();
      } else {
        showToast(`Failed to upload ${file.name}`, "error");
      }
    } catch (error) {
      console.error("Upload error:", error);
      showToast("Upload failed", "error");
    }
  }

  e.target.value = "";
}

async function loadSavedDocuments() {
  const container = document.getElementById("savedDocumentsList");
  if (!container) return;

  try {
    const response = await userApiFetch(
      `${API_BASE}/api/documents/saved-uploads`
    );

    if (response.ok) {
      savedDocuments = await response.json();
      displaySavedDocuments();
    } else {
      container.innerHTML = `
        <div class="empty-state">
          <span class="material-symbols-outlined">folder_open</span>
          <p>Failed to load uploads</p>
        </div>
      `;
    }
  } catch (error) {
    console.error("Load uploads error:", error);
    container.innerHTML = `
      <div class="empty-state">
        <span class="material-symbols-outlined">folder_open</span>
        <p>No saved documents yet. Start uploading!</p>
      </div>
    `;
  }
}

async function loadPersonalDocuments() {
  const container = document.getElementById("personalDocumentsList");
  if (!container) return;
  try {
    const response = await userApiFetch(
      `${API_BASE}/api/personal-document/uploads${activePersonalChatId ? `?chat_id=${encodeURIComponent(activePersonalChatId)}` : ""}`
    );
    personalDocuments = response.ok ? await response.json() : [];

    if (!personalDocuments.length) {
      container.innerHTML = '<div class="empty-state" style="padding: 1.5rem 0;"><p style="font-size: 0.8rem;">No uploads in this session.</p></div>';
      selectedPersonalDocument = null;
      updateSelectedDocBanner(null);
      return;
    }

    // Render list items with selection state and delete control
    container.innerHTML = personalDocuments
      .map((doc) => {
        const isSelected = selectedPersonalDocument?.stored_filename === doc.stored_filename;
        return `
          <div class="personal-doc-item ${isSelected ? "is-selected" : ""}" data-filename="${escapeHtml(doc.stored_filename)}">
            <div class="doc-name-group" title="Select to chat">
              <span class="material-symbols-outlined">description</span>
              <span class="doc-title-text">${escapeHtml(doc.name)}</span>
            </div>
            <div style="display: flex; align-items: center; gap: 2px;">
              <button type="button" class="chat-icon-button open-doc-btn" data-filename="${escapeHtml(doc.stored_filename)}" title="Open file in new tab">
                <span class="material-symbols-outlined" style="font-size: 16px;">open_in_new</span>
              </button>
              <button type="button" class="chat-icon-button delete-doc-btn" data-filename="${escapeHtml(doc.stored_filename)}" title="Remove document">
                <span class="material-symbols-outlined" style="font-size: 16px;">close</span>
              </button>
            </div>
          </div>
        `;
      })
      .join("");

    // Click handler for document selection
    // Click handler for opening document in new tab
    container.querySelectorAll(".open-doc-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openPersonalDocument(btn.dataset.filename);
      });
    });

    // Click handler for document removal
    container.querySelectorAll(".delete-doc-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        deletePersonalDocument(btn.dataset.filename);
      });
    });

    // Restore previously active document from session, or fallback to the first one
    const savedActiveDoc = sessionStorage.getItem("gramsevak_active_doc");
    const targetDoc = personalDocuments.find((d) => d.stored_filename === savedActiveDoc) || personalDocuments[0];

    if (targetDoc) {
      selectPersonalDocument(targetDoc.stored_filename);
    }
  } catch (error) {
    container.innerHTML = '<div class="empty-state"><p>Could not load uploads.</p></div>';
  }
}

function openPersonalDocument(storedFilename) {
  if (!sessionStorage.getItem(TOKEN_KEY)) {
    showToast("Please log in again.", "error");
    return;
  }
  const doc = personalDocuments.find((item) => item.stored_filename === storedFilename);
  return fetchUserDocument(`${API_BASE}/data/uploads/${encodeURIComponent(storedFilename)}`, doc?.name, true);
}

async function handlePersonalDocumentUpload(e) {
  const files = Array.from(e.target.files).slice(0, 10);
  if (!files.length) return;
  if (!activePersonalChatId) await createNewPersonalChat();

  try {
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (!token) throw new Error("Please log in again.");

    let uploadedCount = 0;

    for (const file of files) {
      // Check if file already exists in personalDocuments
      const alreadyUploaded = personalDocuments.find((d) => d.name === file.name);
      if (alreadyUploaded) {
        selectPersonalDocument(alreadyUploaded.stored_filename);
        continue;
      }

      const formData = new FormData();
      formData.append("file", file);
      const response = await userApiFetch(
        `${API_BASE}/api/personal-document/upload?chat_id=${encodeURIComponent(activePersonalChatId)}`,
        { method: "POST", body: formData }
      );

      if (response.ok) {
        uploadedCount++;
      } else {
        const body = await response.json().catch(() => ({}));
        showToast(typeof body.detail === "string" ? body.detail : `Failed to upload ${file.name}`, "error");
      }
    }

    if (uploadedCount > 0) {
      showToast(`${uploadedCount} document${uploadedCount > 1 ? "s" : ""} uploaded`, "success");
      await loadPersonalDocuments();
    }
  } catch (error) {
    console.error("Personal document upload error:", error);
    showToast(error.message || "Upload failed", "error");
  }

  e.target.value = "";
}

function selectPersonalDocument(storedFilename) {
  cancelVoiceInput();
  selectedPersonalDocument = personalDocuments.find((doc) => doc.stored_filename === storedFilename) || null;
  
  // Persist choice across page reloads
  if (selectedPersonalDocument) {
    sessionStorage.setItem("gramsevak_active_doc", storedFilename);
  } else {
    sessionStorage.removeItem("gramsevak_active_doc");
  }

  // Highlight active element in list
  document.querySelectorAll("#personalDocumentsList .personal-doc-item").forEach((el) => {
    el.classList.toggle("is-selected", el.dataset.filename === storedFilename);
  });

  updateSelectedDocBanner(selectedPersonalDocument);
  showToast(`Active: ${selectedPersonalDocument?.name}`, "success");
}

function updateSelectedDocBanner(doc) {
  const selected = document.getElementById("personalDocumentSelected");
  if (!selected) return;

  if (doc) {
    selected.className = "selected-document";
    selected.innerHTML = `
      <span class="material-symbols-outlined">task_alt</span>
      <span>Querying: 
        <a href="#" class="selected-document-link" style="color: var(--primary); font-weight: 600; text-decoration: underline; margin-left: 4px;" title="Click to view file">
          ${escapeHtml(doc.name)}
        </a>
      </span>
    `;
    selected.querySelector(".selected-document-link")?.addEventListener("click", (event) => {
      event.preventDefault();
      openPersonalDocument(doc.stored_filename);
    });
  } else {
    selected.className = "selected-document empty-state";
    selected.innerHTML = `
      <span class="material-symbols-outlined">info</span>
      <span>Select or upload a document to begin chatting.</span>
    `;
  }
}

async function deletePersonalDocument(storedFilename) {
  const doc = personalDocuments.find((d) => d.stored_filename === storedFilename);
  if (!confirm(`Remove "${doc?.name || "this document"}" from this session?`)) return;

  try {
    const token = sessionStorage.getItem(TOKEN_KEY);
    if (!token) throw new Error("Please log in again.");

    // Keep the selected chat in the URL; authentication is carried in the header.
    const chatParam = activePersonalChatId ? `?chat_id=${encodeURIComponent(activePersonalChatId)}` : "";
    const response = await userApiFetch(
      `${API_BASE}/api/personal-document/uploads/${encodeURIComponent(storedFilename)}${chatParam}`,
      { method: "DELETE" }
    );

    if (response.ok) {
      if (selectedPersonalDocument?.stored_filename === storedFilename) {
        selectedPersonalDocument = null;
        sessionStorage.removeItem("gramsevak_active_doc");
      }
      showToast("Document removed", "success");
      await loadPersonalDocuments();
    } else {
      const errData = await response.json().catch(() => ({}));
      showToast(errData.detail || "Failed to remove document", "error");
    }
  } catch (err) {
    console.error("Delete doc error:", err);
    showToast(err.message || "Error removing document", "error");
  }
}

// ========================================================
// PERSONAL DOCS: ANIMATED ASYNC QA
// ========================================================

function showPersonalTypingIndicator() {
  const chatBox = document.getElementById("personalDocumentChatBox");
  if (!chatBox) return null;

  const indicator = document.createElement("div");
  indicator.id = "personalTypingIndicator";
  indicator.className = "personal-chat-message assistant typing-indicator";
  indicator.innerHTML = `
    <span class="typing-dot"></span>
    <span class="typing-dot"></span>
    <span class="typing-dot"></span>
  `;

  chatBox.appendChild(indicator);
  chatBox.scrollTop = chatBox.scrollHeight;
  return indicator;
}

function removePersonalTypingIndicator() {
  const indicator = document.getElementById("personalTypingIndicator");
  if (indicator) {
    indicator.remove();
  }
}

async function askPersonalDocument(e) {
  e.preventDefault();
  cancelVoiceInput();
  const input = document.getElementById("personalDocumentQuery");
  if (!input) return;
  const query = input.value.trim();
  if (!query || !selectedPersonalDocument) {
    showToast("Select a document first.", "error");
    return;
  }

  addPersonalDocumentMessage("user", query);
  input.value = "";
  input.style.height = "auto";

  const askButton = document.querySelector("#personalDocumentQueryForm button[type='submit']");
  const micButton = document.getElementById("personalVoiceBtn");
  if (micButton) micButton.disabled = true;
  if (askButton) {
    askButton.disabled = true;
  }

  showPersonalTypingIndicator();

  try {
    const response = await userApiFetch(
      `${API_BASE}/api/personal-document/query`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query,
          stored_filename: selectedPersonalDocument.stored_filename,
          chat_id: activePersonalChatId,
          language: (currentLanguage === "en" || currentLanguage === "English") ? "en" : "hi",
        }),
      }
    );

    removePersonalTypingIndicator();

    const data = await response.json();
    const finalAnswer = response.ok
      ? cleanPersonalAnswer(data.final_answer)
      : data.detail || "I could not answer from this document.";

    animatePersonalAssistantResponse(finalAnswer);
  } catch (error) {
    removePersonalTypingIndicator();
    animatePersonalAssistantResponse("Connection error. Please try again.");
  } finally {
    if (micButton) micButton.disabled = false;
    if (askButton) {
      askButton.disabled = false;
    }
  }
}

function cleanPersonalAnswer(answer) {
  return String(answer || "")
    .replace(/\s*\*?\(?\s*Document:\s*.*?(?:\)\*|\n|$)/gi, "")
    .replace(/\s*\[Document(?:,\s*[^\]]+)?\]/gi, "")
    .replace(/[ \t]{2,}/g, " ")
    .trim();
}

function animatePersonalAssistantResponse(fullText) {
  const cleanText = cleanPersonalAnswer(
    String(fullText).replace(/^\[OK\]\s*/i, "").trim(),
  );
  const chatBox = document.getElementById("personalDocumentChatBox");
  if (!chatBox) return;

  const messageDiv = document.createElement("div");
  messageDiv.className = "personal-chat-message assistant";
  messageDiv.innerHTML = `
    <span class="msg-label">
      <span class="material-symbols-outlined" style="font-size: 16px;">smart_toy</span>
      GramSevak Assistant
    </span>
    <div class="msg-body">
      <span class="typewriter-content"></span><span class="assistant-typewriter-cursor"></span>
    </div>
  `;

  chatBox.appendChild(messageDiv);
  chatBox.scrollTop = chatBox.scrollHeight;

  const contentSpan = messageDiv.querySelector(".typewriter-content");
  const cursor = messageDiv.querySelector(".assistant-typewriter-cursor");

  let index = 0;
  const stepSize = Math.max(1, Math.floor(cleanText.length / 140));
  const intervalSpeed = 16;

  const timer = setInterval(() => {
    index += stepSize;
    if (index >= cleanText.length) {
      clearInterval(timer);
      cursor.remove();
      const body = messageDiv.querySelector(".msg-body");
      if (body) {
        body.innerHTML = renderStructuredAnswer(cleanText);
      }
    } else {
      contentSpan.textContent = cleanText.slice(0, index);
    }
    chatBox.scrollTop = chatBox.scrollHeight;
  }, intervalSpeed);
}

function addPersonalDocumentMessage(sender, text) {
  const chat = document.getElementById("personalDocumentChatBox");
  if (!chat) return;

  const message = document.createElement("div");
  message.className = `personal-chat-message ${sender}`;

  if (sender === "user") {
    message.innerHTML = `
      <span class="msg-label">You</span>
      <div class="msg-body">${escapeHtml(text)}</div>
    `;
  } else {
    message.innerHTML = `
      <span class="msg-label">
        <span class="material-symbols-outlined" style="font-size: 16px;">smart_toy</span>
        GramSevak Assistant
      </span>
      <div class="msg-body">${renderStructuredAnswer(text)}</div>
    `;
  }

  chat.appendChild(message);
  chat.scrollTop = chat.scrollHeight;
}

function renderStructuredAnswer(text) {
  return String(text)
    .split(/\r?\n/)
    .map((line) => {
      const value = line.trim();
      if (!value) return "";
      if (/^#{1,3}\s+/.test(value)) {
        return `<h4 style="margin: 0.4rem 0; font-weight: 700;">${escapeHtml(value.replace(/^#{1,3}\s+/, ""))}</h4>`;
      }
      if (/^[-*•]\s+/.test(value)) {
        let cleanBullet = escapeHtml(value.replace(/^[-*•]\s+/, ""));
        cleanBullet = cleanBullet.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
        return `<li>${cleanBullet}</li>`;
      }
      let formattedLine = escapeHtml(value);
      formattedLine = formattedLine.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
      return `<p style="margin: 0.35rem 0;">${formattedLine}</p>`;
    })
    .join("")
    .replace(/(<li>.*?<\/li>)+/gs, (items) => `<ul>${items}</ul>`);
}

async function createNewPersonalChat() {
  cancelVoiceInput();
  const response = await userApiFetch(
    `${API_BASE}/api/personal-document/chats`,
    { method: "POST" },
  );
  if (!response.ok) return;
  const chat = await response.json();
  activePersonalChatId = chat.id;
  selectedPersonalDocument = null;

  const chatBox = document.getElementById("personalDocumentChatBox");
  if (chatBox) chatBox.innerHTML = "";

  const docSelected = document.getElementById("personalDocumentSelected");
  if (docSelected) {
    docSelected.className = "selected-document empty-state";
    docSelected.innerHTML = '<span class="material-symbols-outlined">description</span><p>Upload or select a document to begin.</p>';
  }

  await loadPersonalChats();
  await loadPersonalDocuments();
  await loadPersonalDocumentHistory();
}

async function loadPersonalChats() {
  const container = document.getElementById("personalChatList");
  if (!container) return;
  const response = await userApiFetch(
    `${API_BASE}/api/personal-document/chats`,
  );
  if (!response.ok) return;
  const chats = await response.json();
  if (!activePersonalChatId && chats.length) activePersonalChatId = chats[0].id;
    container.innerHTML = chats
      .map(
        (chat) => {
          const parts = String(chat.title).split("·");
          const titleText = parts[0].trim();
          const dateText = parts[1] ? parts[1].trim() : "";

          return `
          <div class="chat-list-row ${chat.id === activePersonalChatId ? "is-selected" : ""}">
            <button type="button" class="chat-list-item" data-chat-id="${escapeHtml(chat.id)}" title="${escapeHtml(chat.title)}">
              <span class="material-symbols-outlined">${chat.is_pinned ? "push_pin" : "chat_bubble"}</span>
              <div style="display: flex; flex-direction: column; overflow: hidden;">
                <span style="white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${escapeHtml(titleText)}</span>
                ${dateText ? `<span style="font-size: 0.7rem; color: var(--text-muted);">${escapeHtml(dateText)}</span>` : ""}
              </div>
            </button>
            <button type="button" class="chat-icon-button pin-chat-button" data-chat-id="${escapeHtml(chat.id)}" aria-label="${chat.is_pinned ? "Unpin" : "Pin"} chat" title="${chat.is_pinned ? "Unpin" : "Pin"}">
              <span class="material-symbols-outlined" style="${chat.is_pinned ? 'color: var(--primary);' : ''}">push_pin</span>
            </button>
            <button type="button" class="chat-icon-button delete-chat-button" data-chat-id="${escapeHtml(chat.id)}" aria-label="Delete chat" title="Delete">
              <span class="material-symbols-outlined">delete</span>
            </button>
          </div>`;
        }
      )
      .join("");
  container
    .querySelectorAll(".chat-list-item")
    .forEach((button) =>
      button.addEventListener("click", () =>
        switchPersonalChat(Number(button.dataset.chatId)),
      ),
    );
  container
    .querySelectorAll(".pin-chat-button")
    .forEach((button) =>
      button.addEventListener("click", () =>
        togglePersonalChatPin(Number(button.dataset.chatId)),
      ),
    );
  container
    .querySelectorAll(".delete-chat-button")
    .forEach((button) =>
      button.addEventListener("click", () =>
        deletePersonalChat(Number(button.dataset.chatId)),
      ),
    );
}

async function togglePersonalChatPin(chatId) {
  const response = await userApiFetch(
    `${API_BASE}/api/personal-document/chats/${encodeURIComponent(chatId)}/pin`,
    { method: "PATCH" },
  );
  if (response.ok) await loadPersonalChats();
}

async function deletePersonalChat(chatId) {
  if (!confirm("Delete this chat, its documents, and its history?")) return;
  const response = await userApiFetch(
    `${API_BASE}/api/personal-document/chats/${encodeURIComponent(chatId)}`,
    { method: "DELETE" },
  );
  if (!response.ok) return;
  if (activePersonalChatId === chatId) {
    activePersonalChatId = null;
    selectedPersonalDocument = null;
    const chatBox = document.getElementById("personalDocumentChatBox");
    if (chatBox) chatBox.innerHTML = "";
  }
  await loadPersonalChats();
  if (!activePersonalChatId) await createNewPersonalChat();
  await loadPersonalDocuments();
  await loadPersonalDocumentHistory();
}

async function switchPersonalChat(chatId) {
  cancelVoiceInput();
  activePersonalChatId = chatId;
  selectedPersonalDocument = null;
  const chatBox = document.getElementById("personalDocumentChatBox");
  if (chatBox) chatBox.innerHTML = "";
  await loadPersonalChats();
  await loadPersonalDocuments();
  await loadPersonalDocumentHistory();
  if (chatBox) {
    requestAnimationFrame(() => {
      chatBox.scrollTop = chatBox.scrollHeight;
    });
  }
}

async function loadPersonalDocumentHistory() {
  const container = document.getElementById("personalDocumentChatBox");
  if (!container) return;

  try {
    const response = await userApiFetch(
      `${API_BASE}/api/personal-document/history${activePersonalChatId ? `?chat_id=${encodeURIComponent(activePersonalChatId)}` : ""}`,
    );
    if (!response.ok) return;
    const history = (await response.json()).filter((item) => item.question);
    container.innerHTML = "";
    if (!history.length) {
      container.innerHTML =
        '<div class="empty-state"><p>Upload a document and ask your first question.</p></div>';
      return;
    }
    history.forEach((item) => {
      addPersonalDocumentMessage("user", item.question);
      addPersonalDocumentMessage(
        "assistant",
        cleanPersonalAnswer(item.answer || "No answer saved."),
      );
    });

    requestAnimationFrame(() => {
      container.scrollTop = container.scrollHeight;
    });
  } catch (error) {
    console.error("History load error:", error);
  }
}

function displaySavedDocuments() {
  const container = document.getElementById("savedDocumentsList");
  if (!container) return;

  if (savedDocuments.length === 0) {
    container.innerHTML = `
      <div class="empty-state">
        <span class="material-symbols-outlined">folder_open</span>
        <p>No saved documents yet. Start uploading!</p>
      </div>
    `;
    return;
  }

  container.innerHTML = savedDocuments
    .map(
      (doc) => `
        <div class="doc-card">
            <div class="doc-info">
                <h4>${escapeHtml(doc.name)}</h4>
                <p>${escapeHtml(doc.date)}</p>
            </div>
            <div class="doc-actions">
                <button class="doc-action-btn saved-download-button" data-document-id="${escapeHtml(doc.id)}">
                    <span class="material-symbols-outlined">download</span>
                </button>
                <button class="doc-action-btn saved-delete-button" data-document-id="${escapeHtml(doc.id)}">
                    <span class="material-symbols-outlined">delete</span>
                </button>
            </div>
        </div>
    `,
    )
    .join("");
  container.querySelectorAll(".saved-download-button").forEach((button) => {
    button.addEventListener("click", () => downloadDocument(button.dataset.documentId));
  });
  container.querySelectorAll(".saved-delete-button").forEach((button) => {
    button.addEventListener("click", () => deleteDocument(button.dataset.documentId));
  });
}

function downloadDocument(docId) {
  const doc = savedDocuments.find((d) => d.id == docId);
  if (doc) {
    showToast(`Downloading ${doc.name}...`, "success");
    return fetchUserDocument(`${API_BASE}/data/uploads/${encodeURIComponent(doc.stored_filename)}`, doc.name);
  }
}

async function deleteDocument(docId) {
  const doc = savedDocuments.find((d) => d.id == docId);
  if (!doc) return;
  if (!confirm(`Delete "${doc.name}"?`)) return;

  try {
    const response = await userApiFetch(
      `${API_BASE}/api/documents/saved-uploads/${encodeURIComponent(doc.stored_filename)}`,
      { method: "DELETE" },
    );

    if (response.ok) {
      showToast(`${doc.name} deleted successfully`, "success");
      await loadSavedDocuments();
    } else {
      showToast(`Failed to delete ${doc.name}`, "error");
    }
  } catch (error) {
    console.error("Delete error:", error);
    showToast("Delete failed", "error");
  }
}

// ========================================================
// ASSISTANT TAB QUERIES & TTS
// ========================================================

// ========================================================
// 3-DOT LOADER & ANIMATED TYPEWRITER REVEAL
// ========================================================

function showTypingIndicator() {
  const chatBox = document.getElementById("chatBox");
  if (!chatBox) return null;

  const indicator = document.createElement("div");
  indicator.id = "assistantTypingIndicator";
  indicator.className = "chat-message typing-indicator";
  indicator.innerHTML = `
    <span class="typing-dot"></span>
    <span class="typing-dot"></span>
    <span class="typing-dot"></span>
  `;

  chatBox.appendChild(indicator);
  chatBox.scrollTop = chatBox.scrollHeight;
  return indicator;
}

function removeTypingIndicator() {
  const indicator = document.getElementById("assistantTypingIndicator");
  if (indicator) {
    indicator.remove();
  }
}

async function sendQuery() {
  cancelVoiceInput();
  const input = document.getElementById("queryInput");
  if (!input) return;
  const query = input.value.trim();
  if (!query) return;

  // Drop hero down to chat mode
  const layout = document.getElementById("chatLayout");
  if (layout && layout.classList.contains("is-empty")) {
    layout.classList.remove("is-empty");
  }

  // Append user bubble
  addChatMessage("user", query);
  input.value = "";
  input.style.height = "auto";

  const sendBtn = document.getElementById("sendBtn");
  if (sendBtn) sendBtn.disabled = true;

  // Show the animated 3 bouncing dots
  showTypingIndicator();

  const activeLang = (currentLanguage === "en" || currentLanguage === "English") ? "en" : "hi";

  try {
    const response = await userApiFetch(`${API_USER}/api/query`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: query,
        language: activeLang,
      }),
    });

    removeTypingIndicator();

    if (response.ok) {
      const data = await response.json();
      animateAssistantResponse(data.final_answer || "No answer found");
    } else {
      animateAssistantResponse("Sorry, I could not process your query.");
    }
  } catch (error) {
    removeTypingIndicator();
    console.error("Query error:", error);
    animateAssistantResponse("Connection error. Please try again.");
  } finally {
    if (sendBtn) sendBtn.disabled = false;
  }
}

function animateAssistantResponse(fullText) {
  const cleanText = String(fullText).replace(/^\[OK\]\s*/i, "").trim();
  const displayText = window.GramSevakSchemeAnswer?.plainText(cleanText) || cleanText;
  const chatBox = document.getElementById("chatBox");
  if (!chatBox) return;

  const messageDiv = document.createElement("div");
  messageDiv.className = "chat-message assistant-message assistant-card";
  messageDiv.innerHTML = `
    <div class="assistant-card-top">
      <div class="assistant-identity-badge">
        <span class="material-symbols-outlined">smart_toy</span>
        <span>GramSevak Assistant</span>
      </div>
      <button type="button" class="assistant-speak-btn" aria-label="Read response aloud" title="Read response aloud" aria-pressed="false" style="opacity: 0; pointer-events: none;">
        <span class="material-symbols-outlined" aria-hidden="true">volume_up</span>
      </button>
    </div>
    <div class="assistant-card-body">
      <span class="typewriter-content"></span><span class="assistant-typewriter-cursor"></span>
    </div>
  `;

  chatBox.appendChild(messageDiv);
  chatBox.scrollTop = chatBox.scrollHeight;

  const contentSpan = messageDiv.querySelector(".typewriter-content");
  const cursor = messageDiv.querySelector(".assistant-typewriter-cursor");
  const speakBtn = messageDiv.querySelector(".assistant-speak-btn");

  let index = 0;
  const stepSize = Math.max(1, Math.floor(displayText.length / 140));
  const intervalSpeed = 16;

  const timer = setInterval(() => {
    index += stepSize;
    if (index >= displayText.length) {
      clearInterval(timer);
      cursor.remove();
      const body = messageDiv.querySelector(".assistant-card-body");
      if (body) {
        body.innerHTML = parseAssistantResponse(cleanText);
      }
      if (speakBtn) {
        speakBtn.style.opacity = "1";
        speakBtn.style.pointerEvents = "auto";
        speakBtn.addEventListener("click", () => speakText(displayText, speakBtn));
      }
    } else {
      contentSpan.textContent = displayText.slice(0, index);
    }
    chatBox.scrollTop = chatBox.scrollHeight;
  }, intervalSpeed);
}

function addChatMessage(sender, text) {
  const chatBox = document.getElementById("chatBox");
  if (!chatBox) return;
  const messageDiv = document.createElement("div");
  messageDiv.className = `chat-message ${sender}-message`;
  messageDiv.textContent = text;
  chatBox.appendChild(messageDiv);
  chatBox.scrollTop = chatBox.scrollHeight;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/\"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function parseAssistantResponse(text) {
  if (window.GramSevakSchemeAnswer) return window.GramSevakSchemeAnswer.render(text);
  return `<p class="assistant-plain">${escapeHtml(text)}</p>`;
}

let speechQueue = [];
let isSpeakingQueue = false;
let activeSpeechButton = null;
let currentSpeechUtterance = null;
let speechSession = 0;

function setSpeechButtonState(button, playing) {
  if (!button) return;
  const label = playing ? "Stop narration" : "Read response aloud";
  button.setAttribute("aria-label", label);
  button.setAttribute("title", label);
  button.setAttribute("aria-pressed", String(playing));
  const icon = button.querySelector(".material-symbols-outlined");
  if (icon) icon.textContent = playing ? "stop" : "volume_up";
}

function stopCurrentSpeech() {
  // Invalidate callbacks before cancel(), which can fire end/error events.
  speechSession++;
  speechQueue = [];
  isSpeakingQueue = false;
  if (currentSpeechUtterance) {
    currentSpeechUtterance.onend = null;
    currentSpeechUtterance.onerror = null;
    currentSpeechUtterance = null;
  }
  setSpeechButtonState(activeSpeechButton, false);
  activeSpeechButton = null;
  if (window.speechSynthesis) window.speechSynthesis.cancel();
}

function speakText(text, button = null) {
  cancelVoiceInput();
  if (button && button === activeSpeechButton && isSpeakingQueue) {
    stopCurrentSpeech();
    return;
  }
  if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
    showToast("Text to speech is not supported in this browser.", "error");
    return;
  }

  stopCurrentSpeech();

  let cleaned = text
    .replace(/[#*_`~📌💰📋📝🛠️•\-]/g, " ")
    .replace(/\[.*?\]/g, "")
    .replace(/:/g, ",")
    .replace(/\r?\n+/g, ". ")
    .replace(/\s+/g, " ")
    .trim();

  if (!cleaned) return;

  const rawSentences = cleaned.match(/[^.!?।]+[.!?।]+|[^.!?।]+$/g) || [cleaned];
  speechQueue = rawSentences.map((s) => s.trim()).filter((s) => s.length > 0);
  if (speechQueue.length === 0) return;

  const voices = window.speechSynthesis.getVoices();
  const containsDevanagari = /[\u0900-\u097F]/.test(cleaned);
  const isHindiMode = currentLanguage === "hi" || currentLanguage === "Hindi" || containsDevanagari;

  let chosenVoice = null;
  if (isHindiMode) {
    chosenVoice =
      voices.find((v) => v.lang === "hi-IN" || v.lang === "hi_IN") ||
      voices.find((v) => v.lang.toLowerCase().startsWith("hi")) ||
      voices.find((v) => /swara|madhur|kalpana|hindi/i.test(v.name));
  } else {
    // Prefer expressive English voices when the browser provides them.
    const englishVoices = voices.filter((v) => /^en(?:[-_]|$)/i.test(v.lang));
    const isUS = (v) => /^en[-_]US$/i.test(v.lang);
    const isNatural = (v) => /natural|neural|premium|enhanced|online/i.test(v.name);
    chosenVoice =
      englishVoices.find((v) => isUS(v) && isNatural(v)) ||
      englishVoices.find(isNatural) ||
      englishVoices.find(isUS) ||
      englishVoices.find((v) => v.default) ||
      englishVoices[0];
  }

  if (!chosenVoice && isHindiMode) {
    chosenVoice =
      voices.find((v) => v.lang === "en-IN" || v.lang === "en_IN") ||
      voices.find((v) => /india|heera|ravi|neerja|prabhat/i.test(v.name)) ||
      voices.find((v) => v.default) ||
      voices[0];
  }

  const session = speechSession;
  activeSpeechButton = button;
  isSpeakingQueue = true;
  setSpeechButtonState(button, true);

  function playNextChunk() {
    if (session !== speechSession) return;
    if (speechQueue.length === 0) {
      stopCurrentSpeech();
      return;
    }

    isSpeakingQueue = true;
    const chunkText = speechQueue.shift();
    const utterance = new SpeechSynthesisUtterance(chunkText);
    currentSpeechUtterance = utterance;

    if (chosenVoice) {
      utterance.voice = chosenVoice;
      utterance.lang = chosenVoice.lang;
    } else {
      utterance.lang = isHindiMode ? "hi-IN" : "en-US";
    }

    utterance.rate = isHindiMode ? 1.05 : 0.97;
    utterance.pitch = 1.0;
    utterance.volume = 1.0;

    utterance.onend = () => {
      if (session !== speechSession || currentSpeechUtterance !== utterance) return;
      currentSpeechUtterance = null;
      playNextChunk();
    };
    utterance.onerror = (e) => {
      if (session !== speechSession || currentSpeechUtterance !== utterance) return;
      if (e.error !== "canceled" && e.error !== "interrupted") {
        console.error("Speech chunk error:", e);
      }
      stopCurrentSpeech();
    };

    try {
      window.speechSynthesis.speak(utterance);
    } catch (error) {
      stopCurrentSpeech();
      showToast("Narration could not start. Please try again.", "error");
    }
  }

  playNextChunk();
}

function addAssistantMessage(text) {
  const cleanText = String(text).replace(/^\[OK\]\s*/i, "").trim();
  const chatBox = document.getElementById("chatBox");
  if (!chatBox) return;

  const messageDiv = document.createElement("div");
  messageDiv.className = "chat-message assistant-message assistant-card";
  messageDiv.innerHTML = `
    <div class="assistant-card-top">
      <button type="button" class="assistant-speak-btn" aria-label="Read response aloud" title="Read response aloud" aria-pressed="false">
        <span class="material-symbols-outlined" aria-hidden="true">volume_up</span>
      </button>
    </div>
    <div class="assistant-card-body">
      ${parseAssistantResponse(cleanText)}
    </div>
  `;

  const speakBtn = messageDiv.querySelector(".assistant-speak-btn");
  if (speakBtn) speakBtn.addEventListener("click", () => speakText(cleanText, speakBtn));

  chatBox.appendChild(messageDiv);
  chatBox.scrollTop = chatBox.scrollHeight;
}

function clearChat() {
  cancelVoiceInput();
  stopCurrentSpeech();
  const chatBox = document.getElementById("chatBox");
  if (chatBox) {
    chatBox.innerHTML = "";
  }
  const layout = document.getElementById("chatLayout");
  if (layout) {
    layout.classList.add("is-empty");
  }
  const input = document.getElementById("queryInput");
  if (input) {
    input.value = "";
    input.style.height = "auto";
    input.focus();
  }
}

function toggleLanguage() {
  cancelVoiceInput();
  const btn = document.getElementById("languageToggle");
  if (currentLanguage === "en" || currentLanguage === "English") {
    currentLanguage = "hi";
    if (btn) btn.textContent = "🇮🇳 हिंदी";
  } else {
    currentLanguage = "en";
    if (btn) btn.textContent = "🇬🇧 English";
  }
}

function startVoice() {
  toggleVoiceInput("voiceBtn", "queryInput");
}

function startPersonalVoice() {
  toggleVoiceInput("personalVoiceBtn", "personalDocumentQuery", 300000);
}

function toggleVoiceInput(buttonId, inputId, maxDurationMs = 20000) {
  const button = document.getElementById(buttonId);
  const input = document.getElementById(inputId);
  if (!button || !input || button.disabled || input.disabled) return;
  let controller = voiceInputControllers.get(buttonId);
  if (!controller) {
    if (!window.GramSevakVoiceInput) return;
    controller = window.GramSevakVoiceInput.createVoiceInput({
      button, input, maxDurationMs, getLanguage: () => currentLanguage,
      beforeStart: stopCurrentSpeech,
      onStart: () => showToast(`Listening for up to ${maxDurationMs / 1000} seconds. Click Stop to finish.`, "success"),
      onError: (message) => showToast(message, "error"),
    });
    voiceInputControllers.set(buttonId, controller);
  }
  controller.toggle();
}

function cancelVoiceInput() {
  window.GramSevakVoiceInput?.cancelActive();
}

// ========================================================
// LIBRARY MANAGEMENT
// ========================================================

async function loadLibrary() {
  const container = document.getElementById("libraryDocumentsList");
  if (!container) return;
  container.innerHTML = '<p class="loading-text">Loading library...</p>';

  try {
    const response = await userApiFetch(`${API_BASE}/api/documents/library`);
    if (response.ok) {
      libraryDocuments = await response.json();
      displayLibrary(libraryDocuments);
    } else {
      container.innerHTML = '<p class="loading-text">Failed to load library</p>';
    }
  } catch (error) {
    console.error("Library load error:", error);
    container.innerHTML = '<p class="loading-text">Failed to load library</p>';
  }
}

function displayLibrary(docs) {
  const container = document.getElementById("libraryDocumentsList");
  if (!container) return;

  if (docs.length === 0) {
    container.innerHTML = '<p class="loading-text">No documents found</p>';
    return;
  }

  container.innerHTML = docs
    .map(
      (doc) => `
        <div class="doc-card">
            <div class="doc-info">
                <h4>${escapeHtml(doc.title)}</h4>
                <p>${escapeHtml(doc.description)}</p>
                <span class="doc-category">${escapeHtml(doc.category)}</span>
            </div>
            <div class="doc-actions">
                <button class="doc-action-btn library-download-button" data-document-id="${escapeHtml(doc.id)}">
                    <span class="material-symbols-outlined">download</span>
                </button>
            </div>
        </div>
    `,
    )
    .join("");
  container.querySelectorAll(".library-download-button").forEach((button) => {
    button.addEventListener("click", () => downloadLibraryDoc(button.dataset.documentId));
  });
}

function filterLibrary() {
  const input = document.getElementById("librarySearch");
  if (!input) return;
  const searchTerm = input.value.toLowerCase();
  const filtered = libraryDocuments.filter(
    (doc) =>
      String(doc.title ?? "").toLowerCase().includes(searchTerm) ||
      String(doc.description ?? "").toLowerCase().includes(searchTerm),
  );
  displayLibrary(filtered);
}

function handleFilterClick(e) {
  document.querySelectorAll(".filter-chip").forEach((chip) => {
    chip.classList.remove("is-active");
  });
  e.target.classList.add("is-active");

  const filter = e.target.dataset.filter;
  if (filter === "all") {
    displayLibrary(libraryDocuments);
  } else {
    const filtered = libraryDocuments.filter((doc) => doc.category === filter);
    displayLibrary(filtered);
  }
}

function downloadLibraryDoc(docId) {
  const doc = libraryDocuments.find((d) => d.id == docId);
  if (doc) {
    showToast(`Downloading ${doc.title}...`, "success");
    return fetchUserDocument(`${API_BASE}/api/documents/${encodeURIComponent(doc.id)}/download`, doc.filename);
  }
}

function showToast(message, type = "success") {
  const toast = document.getElementById("toast");
  if (!toast) return;
  toast.textContent = message;
  toast.className = `toast show ${type}`;
  setTimeout(() => {
    toast.classList.remove("show");
  }, 3000);
}
