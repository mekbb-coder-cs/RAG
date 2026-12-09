(() => {
  "use strict";

  const STORAGE_KEYS = {
    access: "mu_access_token",
    refresh: "mu_refresh_token",
    user: "mu_user",
    theme: "mu_theme",
  };

  const state = {
    accessToken: localStorage.getItem(STORAGE_KEYS.access) || "",
    refreshToken: localStorage.getItem(STORAGE_KEYS.refresh) || "",
    user: safeJsonParse(localStorage.getItem(STORAGE_KEYS.user), null),
    activeView: "chat",
    sessionId: generateSessionId(),
    streamController: null,
    documents: [],
    docPollTimer: null,
    activeCitations: [],
    activeCitationIndex: 0,
    deferredInstallPrompt: null,
  };

  const $ = (id) => document.getElementById(id);

  function safeJsonParse(raw, fallback) {
    if (!raw) return fallback;
    try {
      return JSON.parse(raw);
    } catch {
      return fallback;
    }
  }

  function generateSessionId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return `sess_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  }

  function showToast(message, isError = false) {
    const region = $("toastRegion");
    const toast = document.createElement("div");
    toast.className = `toast${isError ? " toast-error" : ""}`;
    toast.textContent = message;
    region.appendChild(toast);
    setTimeout(() => {
      toast.remove();
    }, 4000);
  }

  function setAlert(el, message, type = "error") {
    if (!message) {
      el.classList.add("hidden");
      el.textContent = "";
      return;
    }
    el.className = `alert alert-${type}`;
    el.textContent = message;
    el.classList.remove("hidden");
  }

  function setButtonLoading(btn, loading) {
    if (!btn) return;
    btn.disabled = loading;
    const spinner = btn.querySelector(".spinner");
    if (spinner) spinner.classList.toggle("hidden", !loading);
  }

  // ---------------- Theme & Network & PWA ----------------
  function initTheme() {
    const saved = localStorage.getItem(STORAGE_KEYS.theme);
    const preferred =
      saved ||
      (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light");
    applyTheme(preferred);
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(STORAGE_KEYS.theme, theme);
  }

  function toggleTheme() {
    const current = document.documentElement.getAttribute("data-theme") || "light";
    applyTheme(current === "dark" ? "light" : "dark");
  }

  function updateNetworkStatus() {
    const online = navigator.onLine;
    const label = online ? "Online" : "Offline";
    [$("networkBadge"), $("loginNetworkBadge")].forEach((badge) => {
      if (!badge) return;
      badge.textContent = label;
      badge.classList.toggle("status-online", online);
      badge.classList.toggle("status-offline", !online);
    });
  }

  function registerPWA() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {
        // Ignore SW registration failure in restricted environments
      });
    }

    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      state.deferredInstallPrompt = e;
      $("installPwaBtn").classList.remove("hidden");
    });

    $("installPwaBtn").addEventListener("click", async () => {
      if (!state.deferredInstallPrompt) return;
      state.deferredInstallPrompt.prompt();
      await state.deferredInstallPrompt.userChoice;
      state.deferredInstallPrompt = null;
      $("installPwaBtn").classList.add("hidden");
    });
  }

  // ---------------- API Client & Auth ----------------
  function saveSession(accessToken, refreshToken, user) {
    state.accessToken = accessToken;
    state.refreshToken = refreshToken;
    state.user = user;
    localStorage.setItem(STORAGE_KEYS.access, accessToken);
    localStorage.setItem(STORAGE_KEYS.refresh, refreshToken);
    localStorage.setItem(STORAGE_KEYS.user, JSON.stringify(user));
  }

  function clearSession() {
    state.accessToken = "";
    state.refreshToken = "";
    state.user = null;
    localStorage.removeItem(STORAGE_KEYS.access);
    localStorage.removeItem(STORAGE_KEYS.refresh);
    localStorage.removeItem(STORAGE_KEYS.user);
    stopDocPolling();
    closeCitationPanel();
  }

  async function extractErrorMessage(res) {
    try {
      const data = await res.json();
      if (data?.error?.message) return data.error.message;
      if (data?.detail) {
        return typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      }
      return `Request failed (${res.status})`;
    } catch {
      return `Request failed (${res.status})`;
    }
  }

  async function tryRefreshToken() {
    if (!state.refreshToken) return false;
    try {
      const res = await fetch("/auth/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: state.refreshToken }),
      });
      if (!res.ok) return false;
      const data = await res.json();
      state.accessToken = data.access_token;
      state.refreshToken = data.refresh_token;
      localStorage.setItem(STORAGE_KEYS.access, data.access_token);
      localStorage.setItem(STORAGE_KEYS.refresh, data.refresh_token);
      return true;
    } catch {
      return false;
    }
  }

  async function apiFetch(path, options = {}, retryOn401 = true) {
    const headers = new Headers(options.headers || {});
    if (state.accessToken) {
      headers.set("Authorization", `Bearer ${state.accessToken}`);
    }

    const res = await fetch(path, { ...options, headers });
    if (res.status === 401 && retryOn401 && state.refreshToken) {
      const refreshed = await tryRefreshToken();
      if (refreshed) {
        return apiFetch(path, options, false);
      }
      clearSession();
      renderAuthView();
      showToast("Session expired. Please sign in again.", true);
      throw new Error("Session expired.");
    }
    return res;
  }

  // ---------------- Role-Aware UI & Navigation ----------------
  function renderAuthView() {
    const isLoggedIn = Boolean(state.accessToken && state.user);
    $("loginView").classList.toggle("hidden", isLoggedIn);
    $("appShell").classList.toggle("hidden", !isLoggedIn);

    if (!isLoggedIn) {
      $("loginUsername").focus();
      return;
    }

    const { username, role, department } = state.user;
    $("userBadge").textContent = `${username} · ${role} (${department})`;

    const canUpload = role === "admin" || role === "instructor";
    const canAdmin = role === "admin" || role === "registrar";
    const isAdminOnly = role === "admin";

    $("navAdminBtn").classList.toggle("hidden", !canAdmin);
    $("uploadCard").classList.toggle("hidden", !canUpload);
    $("docsActionCol").classList.toggle("hidden", !canUpload);
    $("createUserCard").classList.toggle("hidden", !isAdminOnly);

    const deptInput = $("docDeptInput");
    const deptHint = $("deptHint");
    if (role === "instructor" && department !== "ALL") {
      deptInput.value = department;
      deptInput.readOnly = true;
      deptHint.textContent = `Locked to your department (${department}).`;
    } else {
      deptInput.readOnly = false;
      deptHint.textContent = "Use ALL for campus-wide documents, or a code like CS, LAW.";
    }

    switchView("chat");
  }

  function switchView(viewName) {
    if (viewName === "admin" && state.user?.role !== "admin" && state.user?.role !== "registrar") {
      viewName = "chat";
    }
    state.activeView = viewName;

    document.querySelectorAll(".nav-tab").forEach((tab) => {
      const active = tab.dataset.view === viewName;
      tab.classList.toggle("active", active);
      if (active) {
        tab.setAttribute("aria-current", "page");
      } else {
        tab.removeAttribute("aria-current");
      }
    });

    $("chatView").classList.toggle("hidden", viewName !== "chat");
    $("documentsView").classList.toggle("hidden", viewName !== "documents");
    $("adminView").classList.toggle("hidden", viewName !== "admin");

    $("appNav").classList.remove("open");
    $("mobileMenuBtn").setAttribute("aria-expanded", "false");

    if (viewName === "documents") {
      loadDocuments();
    } else {
      stopDocPolling();
    }

    if (viewName === "admin") {
      loadAuditLogs();
    }
  }

  // ---------------- Login & Logout ----------------
  async function handleLogin(e) {
    e.preventDefault();
    const errorEl = $("loginError");
    setAlert(errorEl, "");

    const username = $("loginUsername").value.trim();
    const password = $("loginPassword").value;
    if (!username || !password) {
      setAlert(errorEl, "Please enter both username and password.");
      return;
    }

    const submitBtn = $("loginSubmitBtn");
    setButtonLoading(submitBtn, true);
    try {
      const res = await fetch("/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (!res.ok) {
        const msg = await extractErrorMessage(res);
        setAlert(errorEl, msg);
        return;
      }
      const data = await res.json();
      saveSession(data.access_token, data.refresh_token, data.user);
      $("loginForm").reset();
      renderAuthView();
      showToast(`Welcome, ${data.user.username}`);
    } catch {
      setAlert(errorEl, "Unable to reach the server. Check your connection.");
    } finally {
      setButtonLoading(submitBtn, false);
    }
  }

  async function handleLogout() {
    if (state.streamController) {
      state.streamController.abort();
    }
    if (state.refreshToken) {
      fetch("/auth/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: state.refreshToken }),
      }).catch(() => {});
    }
    clearSession();
    renderAuthView();
  }

  // ---------------- Chat & Streaming SSE ----------------
  function appendUserMessage(text) {
    $("chatEmptyState").classList.add("hidden");
    const row = document.createElement("div");
    row.className = "msg-row user";

    const bubble = document.createElement("div");
    bubble.className = "msg-bubble";
    bubble.textContent = text;

    row.appendChild(bubble);
    $("chatMessages").appendChild(row);
    scrollChatToBottom();
  }

  function createAssistantMessageNode() {
    const row = document.createElement("div");
    row.className = "msg-row assistant";

    const bubble = document.createElement("div");
    bubble.className = "msg-bubble streaming-cursor";
    bubble.textContent = "";

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.textContent = "Retrieving context & generating answer...";

    row.appendChild(bubble);
    row.appendChild(meta);
    $("chatMessages").appendChild(row);
    scrollChatToBottom();

    return { row, bubble, meta };
  }

  function scrollChatToBottom() {
    const container = $("chatMessages");
    container.scrollTop = container.scrollHeight;
  }

  function renderCitedAnswer(bubble, answerText, citations) {
    bubble.textContent = "";
    bubble.classList.remove("streaming-cursor");

    const citeLookup = new Map();
    citations.forEach((c, idx) => {
      const key = `[${c.doc_title}, p. ${c.page_number}]`;
      citeLookup.set(key.toLowerCase(), { citation: c, index: idx });
    });

    const regex = /\[[^\[\],]+?,\s*p\.\s*\d+\]/g;
    let lastIdx = 0;
    let match;

    while ((match = regex.exec(answerText)) !== null) {
      if (match.index > lastIdx) {
        bubble.appendChild(document.createTextNode(answerText.slice(lastIdx, match.index)));
      }
      const tokenText = match[0];
      const found = citeLookup.get(tokenText.toLowerCase());
      if (found) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "cite-inline";
        btn.textContent = tokenText;
        btn.setAttribute("aria-label", `Inspect source ${found.citation.doc_title}, page ${found.citation.page_number}`);
        btn.addEventListener("click", () => openCitationPanel(citations, found.index));
        bubble.appendChild(btn);
      } else {
        bubble.appendChild(document.createTextNode(tokenText));
      }
      lastIdx = regex.lastIndex;
    }

    if (lastIdx < answerText.length) {
      bubble.appendChild(document.createTextNode(answerText.slice(lastIdx)));
    }
  }

  function finalizeAssistantMessage(nodes, payload) {
    const { bubble, meta } = nodes;
    const citations = Array.isArray(payload.citations) ? payload.citations : [];
    renderCitedAnswer(bubble, payload.answer || "", citations);

    if (payload.abstained) {
      const note = document.createElement("div");
      note.className = "abstain-note";
      note.textContent = "No sufficient evidence found in your accessible documents.";
      bubble.appendChild(note);
    }

    if (citations.length > 0) {
      const bar = document.createElement("div");
      bar.className = "citations-bar";
      citations.forEach((c, idx) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "cite-inline";
        chip.textContent = `${c.doc_title} (p. ${c.page_number})`;
        chip.addEventListener("click", () => openCitationPanel(citations, idx));
        bar.appendChild(chip);
      });
      bubble.appendChild(bar);
    }

    meta.textContent = `${payload.retrieved_count ?? 0} chunks retrieved · ${citations.length} verified citation${citations.length === 1 ? "" : "s"}`;
    scrollChatToBottom();
  }

  async function sendChatQuestion(question) {
    if (!question.trim() || state.streamController) return;
    if (!navigator.onLine) {
      showToast("You appear to be offline. Connect to the campus server to query.", true);
      return;
    }

    appendUserMessage(question);
    const nodes = createAssistantMessageNode();
    const controller = new AbortController();
    state.streamController = controller;

    $("sendChatBtn").classList.add("hidden");
    $("stopStreamBtn").classList.remove("hidden");

    let accumulated = "";
    let receivedDone = false;

    try {
      const res = await apiFetch("/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, session_id: state.sessionId }),
        signal: controller.signal,
      });

      if (!res.ok) {
        const msg = await extractErrorMessage(res);
        throw new Error(msg);
      }

      if (!res.body) {
        throw new Error("Streaming response body not available.");
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split("\n\n");
        buffer = events.pop() || "";

        for (const rawEvent of events) {
          const lines = rawEvent.split("\n");
          for (const line of lines) {
            if (!line.startsWith("data:")) continue;
            const jsonStr = line.slice(5).trim();
            if (!jsonStr) continue;
            const evt = safeJsonParse(jsonStr, null);
            if (!evt) continue;

            if (evt.type === "token" && evt.content) {
              accumulated += evt.content;
              nodes.bubble.textContent = accumulated;
              scrollChatToBottom();
            } else if (evt.type === "done") {
              receivedDone = true;
              finalizeAssistantMessage(nodes, evt);
            }
          }
        }
      }

      if (!receivedDone) {
        nodes.bubble.classList.remove("streaming-cursor");
        nodes.meta.textContent = "Stream ended.";
      }
    } catch (err) {
      nodes.bubble.classList.remove("streaming-cursor");
      if (err.name === "AbortError") {
        nodes.meta.textContent = "Generation stopped by user.";
      } else {
        nodes.bubble.textContent = `Error: ${err.message || "Failed to generate answer."}`;
        nodes.meta.textContent = "Request failed";
        showToast(err.message || "Chat request failed", true);
      }
    } finally {
      state.streamController = null;
      $("stopStreamBtn").classList.add("hidden");
      $("sendChatBtn").classList.remove("hidden");
    }
  }

  // ---------------- Citation Side Panel ----------------
  function openCitationPanel(citations, index = 0) {
    if (!citations || citations.length === 0) return;
    state.activeCitations = citations;
    state.activeCitationIndex = Math.max(0, Math.min(index, citations.length - 1));
    renderCitationPanel();
    $("citationPanel").classList.remove("hidden");
    $("panelBackdrop").classList.remove("hidden");
    $("citationPanel").focus();
  }

  function renderCitationPanel() {
    const list = state.activeCitations;
    const idx = state.activeCitationIndex;
    const item = list[idx];
    if (!item) return;

    $("citeDocTitle").textContent = item.doc_title || item.doc_name || "Document";
    $("citePageBadge").textContent = `Page ${item.page_number}`;
    $("citeFileName").textContent = item.doc_name || "";

    const deptBadge = $("citeDeptBadge");
    if (item.department) {
      deptBadge.textContent = item.department;
      deptBadge.classList.remove("hidden");
    } else {
      deptBadge.classList.add("hidden");
    }

    $("citeChunkContent").textContent =
      item.content && item.content.trim()
        ? item.content
        : "Source chunk preview unavailable for this citation.";

    const navFooter = $("citeNavFooter");
    navFooter.classList.toggle("hidden", list.length <= 1);
    $("citeCounter").textContent = `${idx + 1} / ${list.length}`;
    $("prevCiteBtn").disabled = idx === 0;
    $("nextCiteBtn").disabled = idx >= list.length - 1;
  }

  function closeCitationPanel() {
    $("citationPanel").classList.add("hidden");
    $("panelBackdrop").classList.add("hidden");
  }

  // ---------------- Documents & Upload ----------------
  async function loadDocuments() {
    const loadingEl = $("docsLoading");
    const errorEl = $("docsError");
    const emptyEl = $("docsEmpty");
    setAlert(errorEl, "");
    loadingEl.classList.remove("hidden");

    try {
      const res = await apiFetch("/documents");
      if (!res.ok) {
        throw new Error(await extractErrorMessage(res));
      }
      const data = await res.json();
      state.documents = data.documents || [];
      renderDocumentsTable();
      scheduleDocPollingIfNeeded();
    } catch (err) {
      setAlert(errorEl, err.message || "Failed to load documents.");
      emptyEl.classList.add("hidden");
    } finally {
      loadingEl.classList.add("hidden");
    }
  }

  function statusBadgeClass(statusValue) {
    const s = (statusValue || "").toLowerCase();
    if (s === "completed") return "badge-success";
    if (s === "failed") return "badge-danger";
    return "badge-warn";
  }

  function renderDocumentsTable() {
    const tbody = $("docsTableBody");
    const emptyEl = $("docsEmpty");
    const query = ($("docSearchInput").value || "").trim().toLowerCase();
    const canDelete = state.user?.role === "admin" || state.user?.role === "instructor";

    const filtered = state.documents.filter((d) => {
      if (!query) return true;
      return (
        (d.title || "").toLowerCase().includes(query) ||
        (d.doc_name || "").toLowerCase().includes(query) ||
        (d.department || "").toLowerCase().includes(query)
      );
    });

    tbody.textContent = "";
    emptyEl.classList.toggle("hidden", filtered.length > 0);
    $("docsTable").classList.toggle("hidden", filtered.length === 0);

    filtered.forEach((doc) => {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const strong = document.createElement("strong");
      strong.textContent = doc.title || doc.doc_name;
      const sub = document.createElement("div");
      sub.className = "muted small-text";
      sub.textContent = doc.doc_name;
      tdName.appendChild(strong);
      tdName.appendChild(sub);

      const tdDept = document.createElement("td");
      tdDept.textContent = doc.department;

      const tdAccess = document.createElement("td");
      tdAccess.textContent = `${doc.access_level} (${(doc.allowed_roles || []).join(", ")})`;

      const tdPages = document.createElement("td");
      tdPages.textContent = String(doc.total_pages ?? 0);

      const tdStatus = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `badge ${statusBadgeClass(doc.index_status)}`;
      badge.textContent = doc.index_status || "unknown";
      tdStatus.appendChild(badge);

      const tdDate = document.createElement("td");
      tdDate.textContent = doc.upload_date || "";

      tr.append(tdName, tdDept, tdAccess, tdPages, tdStatus, tdDate);

      if (canDelete) {
        const tdAct = document.createElement("td");
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-danger btn-sm";
        delBtn.textContent = "Delete";
        delBtn.addEventListener("click", () => handleDeleteDocument(doc));
        tdAct.appendChild(delBtn);
        tr.appendChild(tdAct);
      }

      tbody.appendChild(tr);
    });
  }

  function scheduleDocPollingIfNeeded() {
    stopDocPolling();
    const hasPending = state.documents.some((d) =>
      ["queued", "processing", "pending"].includes((d.index_status || "").toLowerCase())
    );
    if (hasPending && state.activeView === "documents") {
      state.docPollTimer = setTimeout(loadDocuments, 5000);
    }
  }

  function stopDocPolling() {
    if (state.docPollTimer) {
      clearTimeout(state.docPollTimer);
      state.docPollTimer = null;
    }
  }

  async function handleUploadDocument(e) {
    e.preventDefault();
    const feedback = $("uploadFeedback");
    setAlert(feedback, "");

    const fileInput = $("docFileInput");
    const file = fileInput.files && fileInput.files[0];
    if (!file) {
      setAlert(feedback, "Please choose a .pdf, .txt, or .md file.");
      return;
    }

    const checkedRoles = Array.from(
      $("allowedRolesGroup").querySelectorAll('input[type="checkbox"]:checked')
    ).map((cb) => cb.value);

    if (checkedRoles.length === 0) {
      setAlert(feedback, "Select at least one allowed role.");
      return;
    }

    const formData = new FormData();
    formData.append("file", file);
    formData.append("department", $("docDeptInput").value.trim() || "ALL");
    formData.append("access_level", $("docAccessSelect").value);
    formData.append("allowed_roles", checkedRoles.join(","));

    const submitBtn = $("uploadSubmitBtn");
    setButtonLoading(submitBtn, true);
    try {
      const res = await apiFetch("/documents/upload", {
        method: "POST",
        body: formData,
      });
      if (!res.ok) {
        setAlert(feedback, await extractErrorMessage(res));
        return;
      }
      const data = await res.json();
      setAlert(feedback, `${data.doc_name}: ${data.message}`, "success");
      fileInput.value = "";
      showToast("Document queued for indexing");
      await loadDocuments();
      if (!state.docPollTimer) {
        state.docPollTimer = setTimeout(loadDocuments, 3000);
      }
    } catch (err) {
      setAlert(feedback, err.message || "Upload failed.");
    } finally {
      setButtonLoading(submitBtn, false);
    }
  }

  async function handleDeleteDocument(doc) {
    if (!window.confirm(`Delete "${doc.title || doc.doc_name}" from the index?`)) {
      return;
    }
    try {
      const res = await apiFetch(`/documents/${encodeURIComponent(doc.id)}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        showToast(await extractErrorMessage(res), true);
        return;
      }
      showToast("Document deleted");
      loadDocuments();
    } catch (err) {
      showToast(err.message || "Delete failed", true);
    }
  }

  // ---------------- Admin: Users & Audit Logs ----------------
  async function handleCreateUser(e) {
    e.preventDefault();
    const feedback = $("createUserFeedback");
    setAlert(feedback, "");

    const payload = {
      username: $("newUsername").value.trim(),
      password: $("newUserPassword").value,
      role: $("newUserRole").value,
      department: $("newUserDept").value.trim().toUpperCase() || "ALL",
    };

    try {
      const res = await apiFetch("/admin/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        setAlert(feedback, await extractErrorMessage(res));
        return;
      }
      setAlert(feedback, `User "${payload.username}" (${payload.role}) created.`, "success");
      $("createUserForm").reset();
      $("newUserDept").value = "ALL";
      loadAuditLogs();
    } catch (err) {
      setAlert(feedback, err.message || "Failed to create user.");
    }
  }

  async function loadAuditLogs() {
    const errorEl = $("logsError");
    setAlert(errorEl, "");
    try {
      const res = await apiFetch("/admin/audit-logs?limit=30");
      if (!res.ok) {
        throw new Error(await extractErrorMessage(res));
      }
      const data = await res.json();
      const tbody = $("auditLogsBody");
      tbody.textContent = "";

      (data.logs || []).forEach((log) => {
        const tr = document.createElement("tr");
        const tdTime = document.createElement("td");
        tdTime.textContent = log.created_at || "";

        const tdUser = document.createElement("td");
        tdUser.textContent = `${log.username} (${log.role})`;

        const tdAction = document.createElement("td");
        const badge = document.createElement("span");
        badge.className = "badge badge-info";
        badge.textContent = log.action;
        tdAction.appendChild(badge);

        const tdDetails = document.createElement("td");
        tdDetails.className = "small-text muted";
        tdDetails.textContent = typeof log.details === "string" ? log.details : JSON.stringify(log.details);

        tr.append(tdTime, tdUser, tdAction, tdDetails);
        tbody.appendChild(tr);
      });
    } catch (err) {
      setAlert(errorEl, err.message || "Failed to load audit logs.");
    }
  }

  // ---------------- Event Wiring ----------------
  function bindEvents() {
    $("loginThemeToggle").addEventListener("click", toggleTheme);
    $("themeToggleBtn").addEventListener("click", toggleTheme);

    window.addEventListener("online", updateNetworkStatus);
    window.addEventListener("offline", updateNetworkStatus);

    $("togglePasswordBtn").addEventListener("click", () => {
      const pwd = $("loginPassword");
      const show = pwd.type === "password";
      pwd.type = show ? "text" : "password";
      $("togglePasswordBtn").textContent = show ? "Hide" : "Show";
      $("togglePasswordBtn").setAttribute("aria-label", show ? "Hide password" : "Show password");
    });

    $("loginForm").addEventListener("submit", handleLogin);
    $("logoutBtn").addEventListener("click", handleLogout);

    $("mobileMenuBtn").addEventListener("click", () => {
      const nav = $("appNav");
      const open = nav.classList.toggle("open");
      $("mobileMenuBtn").setAttribute("aria-expanded", String(open));
    });

    document.querySelectorAll(".nav-tab").forEach((tab) => {
      tab.addEventListener("click", () => switchView(tab.dataset.view));
    });

    // Chat
    const chatInput = $("chatInput");
    chatInput.addEventListener("input", () => {
      chatInput.style.height = "auto";
      chatInput.style.height = `${Math.min(chatInput.scrollHeight, 160)}px`;
    });
    chatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        $("chatForm").requestSubmit();
      }
    });

    $("chatForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const q = chatInput.value.trim();
      if (!q || state.streamController) return;
      chatInput.value = "";
      chatInput.style.height = "auto";
      sendChatQuestion(q);
    });

    $("stopStreamBtn").addEventListener("click", () => {
      if (state.streamController) {
        state.streamController.abort();
      }
    });

    $("newChatBtn").addEventListener("click", () => {
      if (state.streamController) state.streamController.abort();
      state.sessionId = generateSessionId();
      const messages = $("chatMessages");
      const empty = $("chatEmptyState");
      messages.textContent = "";
      empty.classList.remove("hidden");
      messages.appendChild(empty);
      closeCitationPanel();
    });

    document.querySelectorAll(".chip[data-prompt]").forEach((chip) => {
      chip.addEventListener("click", () => {
        sendChatQuestion(chip.dataset.prompt);
      });
    });

    // Citation side panel
    $("closeCitationBtn").addEventListener("click", closeCitationPanel);
    $("panelBackdrop").addEventListener("click", closeCitationPanel);
    $("prevCiteBtn").addEventListener("click", () => {
      if (state.activeCitationIndex > 0) {
        state.activeCitationIndex -= 1;
        renderCitationPanel();
      }
    });
    $("nextCiteBtn").addEventListener("click", () => {
      if (state.activeCitationIndex < state.activeCitations.length - 1) {
        state.activeCitationIndex += 1;
        renderCitationPanel();
      }
    });
    $("copyChunkBtn").addEventListener("click", async () => {
      const text = $("citeChunkContent").textContent || "";
      try {
        await navigator.clipboard.writeText(text);
        showToast("Source chunk copied");
      } catch {
        showToast("Clipboard unavailable", true);
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("citationPanel").classList.contains("hidden")) {
        closeCitationPanel();
      }
    });

    // Documents & Admin
    $("uploadForm").addEventListener("submit", handleUploadDocument);
    $("refreshDocsBtn").addEventListener("click", loadDocuments);
    $("docSearchInput").addEventListener("input", renderDocumentsTable);
    $("createUserForm").addEventListener("submit", handleCreateUser);
    $("refreshLogsBtn").addEventListener("click", loadAuditLogs);
  }

  // ---------------- Boot ----------------
  initTheme();
  updateNetworkStatus();
  registerPWA();
  bindEvents();
  renderAuthView();
})();
