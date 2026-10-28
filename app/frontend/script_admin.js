// Admin Panel Configuration
const ADMIN_API_BASE = window.location.origin;
const ADMIN_TOKEN_KEY = "gramsevak_admin_token";
const ADMIN_USERNAME_KEY = "gramsevak_admin_username";

localStorage.removeItem(ADMIN_TOKEN_KEY); // Discard legacy persistent credentials.

// State
let adminToken = sessionStorage.getItem(ADMIN_TOKEN_KEY) || null;
let adminUsername = localStorage.getItem(ADMIN_USERNAME_KEY) || null;
let users = [];
let documents = [];
const adminLoaderStartTime = Date.now();
let adminAuthRetryTimerId = null;
let adminAuthCheckVersion = 0;

function adminRetryDelayMs(response) {
  const seconds = Number(response?.headers?.get("Retry-After"));
  return Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds * 1000, 86400000) : 5000;
}

async function adminApiFetch(path, options = {}) {
  const token = adminToken;
  if (!token) throw new Error("Please log in as an administrator.");
  const url = new URL(path, window.location.origin);
  if (url.origin !== window.location.origin) throw new Error("Untrusted API origin.");
  const headers = new Headers(options.headers || {});
  headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(url.href, { ...options, headers, cache: "no-store", redirect: "error" });
  if (adminToken !== token) throw new Error("Your session changed. Please try again.");
  if ((response.status === 401 || response.status === 403) && adminToken === token) handleAuthError(false);
  if (response.status === 429) showToast(`Too many requests. Please try again in ${Math.ceil(adminRetryDelayMs(response) / 1000)} seconds.`, "error");
  return response;
}

// ========================================================
// GLOBAL LOADER CONTROL
// ========================================================
function hideGlobalLoader(instant = false) {
  const loader = document.getElementById("globalLoader");
  if (!loader) return;

  if (instant) {
    loader.classList.add("fade-out");
    loader.style.display = "none";
    return;
  }

  const elapsed = Date.now() - adminLoaderStartTime;
  const remaining = Math.max(0, 200 - elapsed);

  setTimeout(() => {
    loader.classList.add("fade-out");
    setTimeout(() => {
      loader.style.display = "none";
    }, 200);
  }, remaining);
}

function getApiErrorMessage(error, fallback = "An error occurred") {
  if (!error) return fallback;
  if (typeof error.detail === "string") return error.detail;
  if (Array.isArray(error.detail) && error.detail[0]?.msg) return error.detail[0].msg;
  return fallback;
}

// ========================================================
// INITIALIZATION & AUTH STATE
// ========================================================
document.addEventListener("DOMContentLoaded", () => {
  checkAdminAuth();
  setupEventListeners();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && adminToken) checkAdminAuth();
});

async function checkAdminAuth() {
  const version = ++adminAuthCheckVersion;
  const token = adminToken;
  clearTimeout(adminAuthRetryTimerId);
  adminAuthRetryTimerId = null;
  showAdminLoginForm();
  if (!adminToken) {
    showAdminLoginForm();
    hideGlobalLoader();
    return;
  }

  try {
    const res = await adminApiFetch(`${ADMIN_API_BASE}/api/auth/me`);
    const identity = res.ok ? await res.json() : null;
    if (version !== adminAuthCheckVersion || token !== adminToken) return;
    if (identity?.is_admin === true) {
      showAdminDashboard();
    } else if (res.ok || res.status === 401 || res.status === 403) {
      handleAuthError(false);
      showAdminLoginForm();
    } else {
      showAdminLoginForm();
      clearTimeout(adminAuthRetryTimerId);
      adminAuthRetryTimerId = setTimeout(checkAdminAuth, adminRetryDelayMs(res));
    }
  } catch (err) {
    if (version !== adminAuthCheckVersion || token !== adminToken) return;
    console.error("Admin verification network error:", err);
    showAdminLoginForm();
    clearTimeout(adminAuthRetryTimerId);
    adminAuthRetryTimerId = setTimeout(checkAdminAuth, 5000);
  } finally {
    hideGlobalLoader();
  }
}

function showAdminLoginForm() {
  const loginBox = document.getElementById("adminLoginContainer");
  const dashBox = document.getElementById("adminDashboard");
  if (loginBox) loginBox.classList.remove("hidden");
  if (dashBox) {
    dashBox.hidden = true;
    dashBox.classList.remove("visible");
  }
  document.querySelectorAll(".modal").forEach(modal => {
    modal.hidden = true;
    modal.classList.remove("visible");
  });
}

function showAdminDashboard() {
  clearTimeout(adminAuthRetryTimerId);
  adminAuthRetryTimerId = null;
  const loginBox = document.getElementById("adminLoginContainer");
  const dashBox = document.getElementById("adminDashboard");
  const userTag = document.getElementById("adminUsernameDisplay");

  if (loginBox) loginBox.classList.add("hidden");
  if (dashBox) {
    dashBox.hidden = false;
    dashBox.classList.add("visible");
  }
  if (userTag) userTag.textContent = `${adminUsername || "Admin"} (Admin)`;

  loadUsers();
  loadDocuments();
}

function handleAuthError(showNotification = true) {
  ++adminAuthCheckVersion;
  clearTimeout(adminAuthRetryTimerId);
  adminAuthRetryTimerId = null;
  sessionStorage.removeItem(ADMIN_TOKEN_KEY);
  localStorage.removeItem(ADMIN_TOKEN_KEY);
  localStorage.removeItem(ADMIN_USERNAME_KEY);
  adminToken = null;
  adminUsername = null;
  users = [];
  documents = [];
  for (const id of ["usersList", "libraryList", "activityModalBody", "auditLogList"]) {
    const container = document.getElementById(id);
    if (container) container.textContent = "";
  }
  showAdminLoginForm();
  if (showNotification) {
    showToast("Session expired or unauthorized. Please login again.", "error");
    setTimeout(() => location.reload(), 600);
  }
}

// ========================================================
// EVENT LISTENERS
// ========================================================
function setupEventListeners() {
  document.getElementById("adminLoginForm")?.addEventListener("submit", handleAdminLogin);

  document.querySelectorAll(".nav-item").forEach((item) => {
    item.addEventListener("click", handleNavClick);
  });

  document.getElementById("newUserBtn")?.addEventListener("click", () => openModal("newUserModal"));
  document.getElementById("newUserForm")?.addEventListener("submit", handleNewUser);

  document.getElementById("uploadDocForm")?.addEventListener("submit", handleDocumentUpload);
  document.getElementById("uploadNewDataBtn")?.addEventListener("click", showUploadForm);
  document.getElementById("cancelNewDataBtn")?.addEventListener("click", hideUploadForm);

  document.getElementById("editUserForm")?.addEventListener("submit", handleEditUser);
  document.getElementById("adminLogoutBtn")?.addEventListener("click", handleAdminLogout);
  document.getElementById("refreshAuditBtn")?.addEventListener("click", () => loadAuditLogs());
  document.getElementById("refreshSystemHealthBtn")?.addEventListener("click", loadSystemHealth);
  document.querySelectorAll("[data-close-modal]").forEach(button => {
    button.addEventListener("click", () => closeModal(button.dataset.closeModal));
  });

  document.addEventListener("click", (e) => {
    if (e.target.classList.contains("modal")) {
      e.target.classList.remove("visible");
    }
  });
}

// ========================================================
// AUTH ACTIONS
// ========================================================
async function handleAdminLogin(e) {
  e.preventDefault();
  const version = ++adminAuthCheckVersion;
  clearTimeout(adminAuthRetryTimerId);
  adminAuthRetryTimerId = null;
  const username = document.getElementById("adminUsername").value.trim();
  const password = document.getElementById("adminPassword").value;

  try {
    const submission = window.GramSevakCaptcha ? await window.GramSevakCaptcha.submit(
      `${ADMIN_API_BASE}/api/auth/admin/login`, {username, password},
      {formId: "adminLoginForm", action: "login"}
    ) : {response: await fetch(`${ADMIN_API_BASE}/api/auth/admin/login`, {
      method: "POST",
      cache: "no-store",
      redirect: "error",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    })};
    const response = submission.response;
    if (version !== adminAuthCheckVersion) return;

    if (response.ok) {
      const data = submission.data || await response.json();
      if (version !== adminAuthCheckVersion) return;
      if (data.is_admin !== true || !data.access_token) {
        handleAuthError(false);
        showToast("An administrator account is required.", "error");
        return;
      }
      adminToken = data.access_token;
      adminUsername = username;
      sessionStorage.setItem(ADMIN_TOKEN_KEY, adminToken);
      localStorage.setItem(ADMIN_USERNAME_KEY, username);
      showAdminDashboard();
      showToast("Admin login successful!", "success");
    } else {
      const error = submission.data || await response.json().catch(() => ({}));
      if (version !== adminAuthCheckVersion) return;
      showToast(getApiErrorMessage(error, `Login failed (HTTP ${response.status})`), "error");
    }
  } catch (error) {
    if (version !== adminAuthCheckVersion) return;
    console.error("Admin login error:", error);
    showToast(error.captchaFailure ? error.message : "Connection error", "error");
  }
}

async function handleAdminLogout() {
  if (confirm("Are you sure you want to logout?")) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 5000);
    try {
      const request = adminApiFetch(`${ADMIN_API_BASE}/api/auth/logout`, { method: "POST", keepalive: true, signal: controller.signal });
      handleAuthError(false);
      await request;
    } catch (error) {
      // Local sign-out must remain available if the server is unreachable.
    } finally {
      clearTimeout(timeout);
      handleAuthError(false);
      location.reload();
    }
  }
}

function handleNavClick(e) {
  const tab = e.currentTarget.dataset.tab;

  document.querySelectorAll(".nav-item").forEach((item) => item.classList.remove("is-active"));
  e.currentTarget.classList.add("is-active");

  document.querySelectorAll(".admin-tab").forEach((t) => t.classList.remove("is-active"));
  document.getElementById(`${tab}Tab`)?.classList.add("is-active");

  if (tab === "settings") {
    loadSystemHealth();
  }
  if (tab === "audit") loadAuditLogs();
}

async function loadAuditLogs() {
  const container = document.getElementById("auditLogList");
  if (!container) return;
  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/api/admin/audit-logs?limit=20`);
    if (!response.ok) throw new Error("Unable to load the audit log.");
    const data = await response.json();
    container.innerHTML = (data.events || []).map(event => `
      <article class="user-card">
        <h3>${escapeHtml(event.action)}</h3>
        <p>${escapeHtml(event.actor_username || "Unauthenticated request")} · ${escapeHtml(event.occurred_at)}</p>
        <p>${escapeHtml(event.resource_type)} ${escapeHtml(event.resource_id ?? "")} · ${escapeHtml(event.outcome)} (HTTP ${escapeHtml(event.status_code)})</p>
        ${event.changes?.fields?.length ? `<p>Changed fields: ${event.changes.fields.map(escapeHtml).join(", ")}</p>` : ""}
        ${["is_admin", "is_active"].filter(name => event.changes?.[name]).map(name => `<p>${escapeHtml(name)}: ${escapeHtml(event.changes[name].before)} → ${escapeHtml(event.changes[name].after)}</p>`).join("")}
      </article>`).join("") || "<p>No changes recorded yet.</p>";
  } catch (error) {
    container.textContent = "Unable to load the audit log. Please try again.";
  }
}

// ========================================================
// USER MANAGEMENT
// ========================================================
async function loadUsers() {
  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/users`);
    if (response.ok) {
      users = await response.json();
      displayUsers();
    } else {
      if (response.status === 401 || response.status === 403) return handleAuthError();
      showToast("Failed to load users", "error");
    }
  } catch (error) {
    console.error("Load users error:", error);
    showToast("Connection error", "error");
  }
}

function displayUsers() {
  const container = document.getElementById("usersList");
  if (!container) return;

  if (!users.length) {
    container.innerHTML = '<p class="loading-state">No users found</p>';
    return;
  }

  container.innerHTML = users
    .map(
      (user) => `
        <div class="user-card">
          <div class="user-header">
            <div class="user-title-group">
              <span class="user-name">${escapeHtml(user.username)}</span>
              ${user.is_admin ? '<span class="user-badge admin-badge">Admin</span>' : ""}
            </div>
            <span class="user-status-pill ${user.is_active ? "is-active" : "is-inactive"}">
              <span class="status-dot"></span>
              ${user.is_active ? "Active" : "Inactive"}
            </span>
          </div>

          <div class="user-info">
            <div class="info-line">
              <span class="info-label">Email</span>
              <span class="info-value" title="${escapeHtml(user.email || "")}">${escapeHtml(user.email || "Not Provided")}</span>
            </div>
            <div class="info-line">
              <span class="info-label">Joined</span>
              <span class="info-value">${user.created_at ? new Date(user.created_at).toLocaleDateString() : "N/A"}</span>
            </div>
          </div>

          <div class="user-actions">
            <button class="btn btn-action btn-edit" data-user-action="edit" data-user-id="${escapeHtml(user.id)}" title="Edit user details">
              <span class="material-symbols-outlined">edit</span>
              <span>Edit</span>
            </button>
            ${
              !user.is_admin
                ? `
                  <button class="btn btn-action btn-activity" data-user-action="activity" data-user-id="${escapeHtml(user.id)}" title="View user history">
                    <span class="material-symbols-outlined">history</span>
                    <span>Activity</span>
                  </button>
                  <button class="btn btn-action ${user.is_active ? "btn-deactivate" : "btn-activate"}" data-user-action="status" data-user-id="${escapeHtml(user.id)}" title="${user.is_active ? "Deactivate" : "Activate"} user">
                    <span class="material-symbols-outlined">${user.is_active ? "block" : "check_circle"}</span>
                    <span>${user.is_active ? "Deactivate" : "Activate"}</span>
                  </button>
                  <button class="btn btn-action btn-delete" data-user-action="delete" data-user-id="${escapeHtml(user.id)}" title="Delete user">
                    <span class="material-symbols-outlined">delete</span>
                  </button>
                `
                : '<div class="root-account-badge"><span class="material-symbols-outlined">shield</span><span>Protected Account</span></div>'
            }
          </div>
        </div>
      `
    )
    .join("");
  container.querySelectorAll("[data-user-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const userId = button.dataset.userId;
      switch (button.dataset.userAction) {
        case "edit": return openEditUserModal(userId);
        case "activity": return viewUserActivity(userId);
        case "delete": return deleteUser(userId);
        case "status": {
          const user = users.find((item) => String(item.id) === userId);
          if (user) return toggleUserStatus(userId, !user.is_active);
        }
      }
    });
  });
}

async function handleNewUser(e) {
  e.preventDefault();
  const username = document.getElementById("newUsername").value.trim();
  const email = document.getElementById("newUserEmail").value.trim();
  const password = document.getElementById("newUserPassword").value;
  const isAdmin = document.getElementById("isAdminCheck").checked;

  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/users`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username,
        email: email || null,
        password,
        is_admin: isAdmin,
      }),
    });

    if (response.ok) {
      closeModal("newUserModal");
      document.getElementById("newUserForm").reset();
      showToast("User created successfully", "success");
      loadUsers();
    } else {
      const error = await response.json().catch(() => ({}));
      showToast(getApiErrorMessage(error, "Failed to create user"), "error");
    }
  } catch (error) {
    console.error("Create user error:", error);
    showToast("Connection error", "error");
  }
}

function openEditUserModal(userId) {
  const user = users.find((u) => String(u.id) === String(userId));
  if (!user) return;

  document.getElementById("editUserId").value = user.id;
  document.getElementById("editUsername").value = user.username || "";
  document.getElementById("editUserEmail").value = user.email || "";
  document.getElementById("editUserPassword").value = "";
  document.getElementById("editIsAdminCheck").checked = Boolean(user.is_admin);

  openModal("editUserModal");
}

async function handleEditUser(e) {
  e.preventDefault();
  const userId = document.getElementById("editUserId").value;
  const username = document.getElementById("editUsername").value.trim();
  const email = document.getElementById("editUserEmail").value.trim();
  const password = document.getElementById("editUserPassword").value;
  const isAdmin = document.getElementById("editIsAdminCheck").checked;

  try {
    const payload = {
      username,
      email: email || null,
      is_admin: isAdmin,
    };
    if (password && password.trim()) {
      payload.password = password.trim();
    }

    const response = await adminApiFetch(`${ADMIN_API_BASE}/users/${encodeURIComponent(userId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (response.ok) {
      closeModal("editUserModal");
      showToast("User details updated successfully", "success");
      loadUsers();
    } else {
      const error = await response.json().catch(() => ({}));
      showToast(getApiErrorMessage(error, "Failed to update user"), "error");
    }
  } catch (error) {
    console.error("Update user error:", error);
    showToast("Connection error", "error");
  }
}

async function toggleUserStatus(userId, makeActive) {
  const action = makeActive ? "activate" : "deactivate";
  if (!confirm(`Are you sure you want to ${action} this user?`)) return;

  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/users/${encodeURIComponent(userId)}/status`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_active: makeActive }),
    });

    if (response.ok) {
      showToast(`User ${action}d successfully`, "success");
      loadUsers();
    } else {
      const error = await response.json().catch(() => ({}));
      showToast(getApiErrorMessage(error, `Failed to ${action} user`), "error");
    }
  } catch (error) {
    console.error("Toggle user status error:", error);
    showToast("Connection error", "error");
  }
}

async function deleteUser(userId) {
  if (!confirm("Are you sure you want to delete this user? This action cannot be undone.")) return;

  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/users/${encodeURIComponent(userId)}`, {
      method: "DELETE",
    });

    if (response.ok) {
      showToast("User deleted successfully", "success");
      loadUsers();
    } else {
      const error = await response.json().catch(() => ({}));
      showToast(getApiErrorMessage(error, "Failed to delete user"), "error");
    }
  } catch (error) {
    console.error("Delete user error:", error);
    showToast("Connection error", "error");
  }
}

// ========================================================
// USER ACTIVITY AUDIT MODAL
// ========================================================
async function viewUserActivity(userId) {
  openModal("userActivityModal");
  const modalBody = document.getElementById("activityModalBody");
  const modalTitle = document.getElementById("activityModalTitle");
  const modalSubtitle = document.getElementById("activityModalSubtitle");

  modalBody.innerHTML = '<p class="loading-state">Loading citizen query logs...</p>';

  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/api/admin/users/${encodeURIComponent(userId)}/activity`);
    if (!response.ok) throw new Error("Could not fetch user activity");

    const data = await response.json();
    modalTitle.textContent = `Activity: ${data.username}`;
    modalSubtitle.textContent = `${data.uploads_count} uploaded documents · ${data.history.length} logged inquiries`;

    if (!data.history.length) {
      modalBody.innerHTML = '<div class="loading-state"><p>No document inquiries logged for this user yet.</p></div>';
      return;
    }

    modalBody.innerHTML = `
      <div class="activity-timeline">
        ${data.history.map(item => `
          <div class="timeline-item">
            <div class="timeline-header">
              <span class="timeline-doc"><span class="material-symbols-outlined">description</span> ${escapeHtml(item.document_name)}</span>
              <span class="timeline-date">${escapeHtml(item.date)}</span>
            </div>
            <div class="timeline-q"><strong>Q:</strong> ${escapeHtml(item.question)}</div>
            <div class="timeline-a">${escapeHtml(item.answer || "No answer recorded.")}</div>
          </div>
        `).join("")}
      </div>
    `;
  } catch (err) {
    modalBody.innerHTML = `<p class="loading-state" style="color: var(--danger);">${escapeHtml(err.message)}</p>`;
  }
}

// ========================================================
// LIVE TELEMETRY POLL
// ========================================================
async function loadSystemHealth() {
  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/api/admin/system-health`);
    if (!response.ok) return;

    const data = await response.json();
    const uptimeEl = document.getElementById("uptimeMetric");
    const storageEl = document.getElementById("storageMetric");
    const userCountEl = document.getElementById("userCountMetric");

    if (uptimeEl) uptimeEl.textContent = data.uptime;
    if (storageEl) storageEl.textContent = `${data.total_storage_mb} MB (${data.total_saved_uploads + data.total_personal_uploads} files)`;
    if (userCountEl) userCountEl.textContent = data.total_users;
  } catch (err) {
    console.error("Health poll error:", err);
  }
}

// ========================================================
// LIBRARY MANAGEMENT
// ========================================================
async function loadDocuments() {
  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/documents`);
    if (response.ok) {
      documents = await response.json();
      displayDocuments();
    } else {
      if (response.status === 401 || response.status === 403) return handleAuthError();
      showToast("Failed to load documents", "error");
    }
  } catch (error) {
    console.error("Load documents error:", error);
    showToast("Connection error", "error");
  }
}

function displayDocuments() {
  const container = document.getElementById("libraryList");
  const uploadArea = document.getElementById("uploadArea");
  const uploadNewDataButton = document.getElementById("uploadNewDataBtn");
  const cancelNewDataButton = document.getElementById("cancelNewDataBtn");
  if (!container) return;

  if (uploadArea) {
    if (!documents.length) {
      uploadArea.classList.remove("hidden");
    } else if (!uploadArea.dataset.openedForNewData) {
      uploadArea.classList.add("hidden");
    }
  }
  if (uploadNewDataButton) {
    uploadNewDataButton.classList.toggle("hidden", documents.length === 0);
  }
  if (cancelNewDataButton) {
    cancelNewDataButton.classList.toggle("hidden", documents.length === 0);
  }

  if (!documents.length) {
    container.innerHTML = "";
    return;
  }

  container.innerHTML = documents
    .map(
      (doc) => `
        <div class="doc-card">
          <div class="doc-header">
            <div class="doc-title">${escapeHtml(doc.title)}</div>
            <span class="doc-category">${escapeHtml(doc.category || "General")}</span>
          </div>
          <div class="doc-description">${escapeHtml(doc.description || "No description")}</div>
          <div class="doc-actions">
            <button class="btn btn-secondary" data-document-action="download" data-document-id="${escapeHtml(doc.id)}">
              <span class="material-symbols-outlined">download</span> Download
            </button>
            <button class="btn btn-danger" data-document-action="delete" data-document-id="${escapeHtml(doc.id)}">
              <span class="material-symbols-outlined">delete</span> Delete
            </button>
          </div>
        </div>
      `
    )
    .join("");
  container.querySelectorAll("[data-document-action]").forEach((button) => {
    button.addEventListener("click", () => {
      if (button.dataset.documentAction === "download") return downloadDocument(button.dataset.documentId);
      if (button.dataset.documentAction === "delete") return deleteDocument(button.dataset.documentId);
    });
  });
}

function showUploadForm() {
  const uploadArea = document.getElementById("uploadArea");
  if (!uploadArea) return;

  uploadArea.dataset.openedForNewData = "true";
  uploadArea.classList.remove("hidden");
  uploadArea.scrollIntoView({ behavior: "smooth", block: "start" });
}

function hideUploadForm() {
  const uploadArea = document.getElementById("uploadArea");
  const uploadForm = document.getElementById("uploadDocForm");
  if (!uploadArea) return;

  uploadForm?.reset();
  delete uploadArea.dataset.openedForNewData;
  uploadArea.classList.toggle("hidden", documents.length > 0);
}

async function handleDocumentUpload(e) {
  e.preventDefault();
  const fileInput = document.getElementById("docFile");
  if (!fileInput?.files.length) {
    showToast("Please select a file", "error");
    return;
  }

  const formData = new FormData();
  formData.append("title", document.getElementById("docTitle").value.trim());
  formData.append("category", document.getElementById("docCategory").value);
  formData.append("description", document.getElementById("docDescription").value.trim());
  formData.append("file", fileInput.files[0]);

  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/documents`, {
      method: "POST",
      body: formData,
    });

    if (response.ok) {
      document.getElementById("uploadDocForm").reset();
      const uploadArea = document.getElementById("uploadArea");
      if (uploadArea) delete uploadArea.dataset.openedForNewData;
      showToast("Document uploaded successfully", "success");
      loadDocuments();
    } else {
      const error = await response.json().catch(() => ({}));
      showToast(getApiErrorMessage(error, "Failed to upload document"), "error");
    }
  } catch (error) {
    console.error("Upload document error:", error);
    showToast("Connection error", "error");
  }
}

async function downloadDocument(docId) {
  const doc = documents.find((d) => d.id == docId);
  if (!doc) return;
  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/documents/${encodeURIComponent(doc.id)}/download`);
    if (!response.ok) throw new Error("Unable to download this document.");
    const blobUrl = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = doc.filename || "document";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
  } catch (error) {
    showToast(error.message || "Download failed", "error");
  }
}

async function deleteDocument(docId) {
  if (!confirm("Are you sure you want to delete this document?")) return;

  try {
    const response = await adminApiFetch(`${ADMIN_API_BASE}/documents/${encodeURIComponent(docId)}`, {
      method: "DELETE",
    });

    if (response.ok) {
      showToast("Document deleted successfully", "success");
      loadDocuments();
    } else {
      showToast("Failed to delete document", "error");
    }
  } catch (error) {
    console.error("Delete document error:", error);
    showToast("Connection error", "error");
  }
}

// ========================================================
// UTILITIES (MODALS, TOAST, ESCAPING)
// ========================================================
function openModal(modalId) {
  const modal = document.getElementById(modalId);
  if (modal) {
    modal.hidden = false;
    modal.classList.add("visible");
  }
}

function closeModal(modalId) {
  const modal = document.getElementById(modalId);
  if (modal) {
    modal.hidden = true;
    modal.classList.remove("visible");
  }
}

function showToast(message, type = "success") {
  const toast = document.getElementById("toast");
  if (!toast) return;
  toast.textContent = message;
  toast.className = `toast show ${type}`;
  setTimeout(() => toast.classList.remove("show"), 3000);
}

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
