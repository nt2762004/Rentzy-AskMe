/**
 * RENTZY KNOWLEDGE BASE ADMIN DASHBOARD CONTROLLER
 * Connects directly to FastAPI backend, PostgreSQL, and Qdrant Cloud.
 */

const API_BASE = "/api/v1/knowledge";
const PRODUCT_API_BASE = "/api/v1/products";
const VISUAL_EVAL_API_BASE = "/api/v1/visual-evaluation";

// State
let allDocuments = [];
let documentsCacheReady = false;
let documentsLoadGeneration = 0;
let selectedFiles = [];
let selectedDocIds = new Set();
let catalogSyncPollTimer = null;
let catalogVisualSyncPollTimer = null;
let visualBenchmarkPollTimer = null;
let adminAuthenticated = false;
let activeAdminView = "overview";
let chunkDisplayMode = "markdown";
let currentInspectDoc = null;
let currentPreviewChunks = [];

const ADMIN_VIEWS = {
  overview: ["TỔNG QUAN", "Tổng quan kho tri thức", "Theo dõi tài liệu và trạng thái dữ liệu AI.", "overview"],
  documents: ["TÀI LIỆU & TRI THỨC", "Thư viện tài liệu", "Tra cứu, lọc và quản lý tài liệu trong kho tri thức.", "documents"],
  upload: ["TÀI LIỆU & TRI THỨC", "Nạp tài liệu", "Thêm tài liệu Word vào kho tri thức.", "documents"],
  rag: ["TÀI LIỆU & TRI THỨC", "Kiểm thử RAG", "Kiểm tra kết quả truy xuất cho câu hỏi của khách hàng.", "documents"],
  "catalog-images": ["CATALOG", "Catalog hình ảnh", "Đồng bộ sản phẩm và fingerprint ảnh.", "catalog-images"],
  "visual-retrieval": ["CATALOG", "Visual retrieval", "Đồng bộ embedding ảnh cho truy xuất sản phẩm.", "catalog-images"],
  "visual-benchmark": ["CATALOG", "Visual benchmark", "Đo chất lượng truy xuất hình ảnh trên các case có nhãn.", "catalog-images"],
  brands: ["CATALOG", "Đồng bộ thương hiệu", "Cập nhật danh mục thương hiệu từ Rentzy.", "catalog-images"],
  integrations: ["TÍCH HỢP", "Google Drive xuất tư vấn", "Theo dõi kết nối và trạng thái xuất file tư vấn.", "integrations"]
};

function isAdminViewActive(view) {
  return adminAuthenticated && activeAdminView === view;
}

function stopAdminPolling() {
  stopBrandSyncPolling();
  stopCatalogSyncPolling();
  stopCatalogVisualSyncPolling();
  stopVisualBenchmarkPolling();
}

function closeAdminSidebar({ restoreFocus = false } = {}) {
  const sidebar = document.getElementById("adminSidebar");
  const wasOpen = sidebar.classList.contains("is-open");
  sidebar.classList.remove("is-open");
  sidebar.inert = window.matchMedia("(max-width: 900px)").matches;
  document.getElementById("sidebarBackdrop").hidden = true;
  document.getElementById("sidebarToggle").setAttribute("aria-expanded", "false");
  if (wasOpen && restoreFocus) document.getElementById("sidebarToggle").focus();
}

function loadActiveAdminView() {
  if (!adminAuthenticated) return;
  const loaders = {
    overview: loadStats,
    documents: loadDocuments,
    "catalog-images": loadCatalogSyncStatus,
    "visual-retrieval": loadCatalogVisualSyncStatus,
    "visual-benchmark": loadVisualBenchmark,
    brands: loadBrandSyncStatus,
    integrations: loadDriveStatus
  };
  loaders[activeAdminView]?.();
}

function activateAdminView() {
  const requested = window.location.hash.slice(1);
  const nextView = Object.hasOwn(ADMIN_VIEWS, requested) ? requested : "overview";
  if (nextView !== activeAdminView) stopAdminPolling();
  activeAdminView = nextView;
  document.querySelectorAll("[data-admin-screen]").forEach(screen => {
    screen.hidden = screen.dataset.adminScreen !== nextView;
  });
  const [group, title, description, sidebarGroup] = ADMIN_VIEWS[nextView];
  document.querySelectorAll("[data-admin-group]").forEach(link => {
    if (link.dataset.adminGroup === sidebarGroup) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  document.querySelectorAll("[data-admin-subnav]").forEach(nav => {
    nav.hidden = nav.dataset.adminSubnav !== sidebarGroup;
  });
  document.querySelectorAll("[data-admin-view]").forEach(link => {
    if (link.dataset.adminView === nextView) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  document.getElementById("adminViewGroup").textContent = group;
  document.getElementById("adminViewTitle").textContent = title;
  document.getElementById("adminViewDescription").textContent = description;
  document.getElementById("btnRefreshDocs").hidden = nextView !== "documents";
  closeAdminSidebar();
  loadActiveAdminView();
}

function initAdminNavigation() {
  const sidebar = document.getElementById("adminSidebar");
  const toggle = document.getElementById("sidebarToggle");
  toggle.addEventListener("click", () => {
    const open = !sidebar.classList.contains("is-open");
    sidebar.classList.toggle("is-open", open);
    sidebar.inert = !open;
    document.getElementById("sidebarBackdrop").hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    if (open) sidebar.querySelector('[aria-current="page"]')?.focus();
  });
  document.getElementById("sidebarClose").addEventListener("click", () => closeAdminSidebar({ restoreFocus: true }));
  document.getElementById("sidebarBackdrop").addEventListener("click", () => closeAdminSidebar({ restoreFocus: true }));
  sidebar.addEventListener("keydown", event => {
    if (event.key === "Escape") closeAdminSidebar({ restoreFocus: true });
    if (event.key === "Tab" && sidebar.classList.contains("is-open")) {
      const items = Array.from(sidebar.querySelectorAll("button, a"));
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
  sidebar.querySelectorAll("[data-admin-group]").forEach(link => {
    link.addEventListener("click", () => {
      closeAdminSidebar();
      if (window.location.hash === link.getAttribute("href")) {
        activateAdminView();
        document.getElementById("adminViewTitle").focus();
      }
    });
  });
  window.addEventListener("hashchange", () => {
    activateAdminView();
    document.getElementById("adminViewTitle").focus();
  });
  window.matchMedia("(max-width: 900px)").addEventListener("change", () => closeAdminSidebar());
  activateAdminView();
}

/* ============================================================
   ADMIN AUTHENTICATION & SECURE ACCESS CONTROLLER
   ============================================================ */

const AUTH_STORAGE_KEY = "rentzy_admin_token";
let driveRedirectOutcome = null;

function setAuthError(message) {
  const error = document.getElementById("adminAuthError");
  if (error) { error.textContent = message || ""; error.hidden = !message; }
}

function getAdminToken() {
  try {
    return sessionStorage.getItem(AUTH_STORAGE_KEY);
  } catch (_) {
    return null;
  }
}

function setAdminToken(token) {
  try {
    sessionStorage.setItem(AUTH_STORAGE_KEY, token);
  } catch (_) {}
}

function removeAdminToken() {
  try {
    sessionStorage.removeItem(AUTH_STORAGE_KEY);
    localStorage.removeItem(AUTH_STORAGE_KEY);
  } catch (_) {}
}

async function fetchAdminAuth(url, options = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timeout);
  }
}

function showAdminAuthOverlay() {
  adminAuthenticated = false;
  documentsCacheReady = false;
  documentsLoadGeneration += 1;
  allDocuments = [];
  selectedDocIds.clear();
  document.getElementById("documentsTableBody")?.replaceChildren();
  stopAdminPolling();
  closeAdminSidebar();
  document.querySelector(".admin-shell").inert = true;
  const overlay = document.getElementById("adminAuthOverlay");
  const logoutBtn = document.getElementById("btnAdminLogout");
  const pwdInput = document.getElementById("adminPasswordInput");
  document.getElementById("driveConnectActions")?.setAttribute("hidden", "");
  if (overlay) overlay.classList.remove("auth-hidden");
  if (logoutBtn) logoutBtn.style.display = "none";
  setAuthError("");
  if (pwdInput) {
    pwdInput.value = "";
    pwdInput.classList.remove("input-error");
  }
  setTimeout(() => pwdInput?.focus(), 100);
}

function hideAdminAuthOverlay() {
  adminAuthenticated = true;
  document.querySelector(".admin-shell").inert = false;
  const overlay = document.getElementById("adminAuthOverlay");
  const logoutBtn = document.getElementById("btnAdminLogout");
  if (overlay) overlay.classList.add("auth-hidden");
  if (logoutBtn) logoutBtn.style.display = "inline-flex";
}

async function authFetch(url, options = {}) {
  const token = getAdminToken();
  const headers = new Headers(options.headers || {});
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const opts = { ...options, headers };
  const res = await fetch(url, opts);
  if (res.status === 401) {
    removeAdminToken();
    showAdminAuthOverlay();
    throw new Error("Phiên làm việc hết hạn hoặc chưa đăng nhập.");
  }
  return res;
}

async function checkAdminAuth() {
  const token = getAdminToken();
  if (!token) {
    showAdminAuthOverlay();
    return false;
  }

  try {
    const res = await fetchAdminAuth("/api/v1/auth/admin-verify", {
      headers: { "Authorization": `Bearer ${token}` }
    });
    if (res.status === 401) {
      removeAdminToken();
      showAdminAuthOverlay();
      return false;
    }
    if (!res.ok) throw new Error("Verify failed");
    const data = await res.json();
    if (data.valid) {
      hideAdminAuthOverlay();
      return true;
    } else {
      removeAdminToken();
      showAdminAuthOverlay();
      return false;
    }
  } catch (_) {
    showAdminAuthOverlay();
    setAuthError("Không thể kiểm tra phiên Admin lúc này. Vui lòng thử lại.");
    return false;
  }
}

async function handleAdminLogin() {
  const pwdInput = document.getElementById("adminPasswordInput");
  const submitBtn = document.getElementById("btnAdminLoginSubmit");
  const pwd = pwdInput ? pwdInput.value : "";

  function showError(msg) {
    setAuthError(msg);
    if (pwdInput) {
      pwdInput.classList.add("input-error");
      pwdInput.focus();
    }
  }

  if (!pwd) {
    showError("Vui lòng nhập mật khẩu Admin.");
    return;
  }

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.innerHTML = "<span>Đang xác thực...</span>";
  }

  try {
    const res = await fetchAdminAuth("/api/v1/auth/admin-login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: pwd })
    });

    const data = await res.json();
    if (!res.ok || !data.success) {
      showError(data.detail || "Không thể đăng nhập Admin.");
      return;
    }

    setAdminToken(data.token);
    if (pwdInput) pwdInput.value = "";
    hideAdminAuthOverlay();
    loadActiveAdminView();
  } catch (err) {
    showError("Không thể kết nối đến máy chủ xác thực. Vui lòng thử lại!");
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.querySelector("span").textContent = "Đăng nhập";
    }
  }
}

async function handleAdminLogout() {
  try {
    await authFetch("/api/v1/auth/admin-logout", { method: "POST" });
  } catch (_) {}
  removeAdminToken();
  showAdminAuthOverlay();
}

function initAdminAuthListeners() {
  const form = document.getElementById("adminLoginForm");
  const pwdInput = document.getElementById("adminPasswordInput");
  const toggleBtn = document.getElementById("btnTogglePassword");
  const logoutBtn = document.getElementById("btnAdminLogout");
  const eyeIcon = document.getElementById("eyeIcon");

  if (form) {
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      handleAdminLogin();
    });
  }

  if (pwdInput) {
    pwdInput.addEventListener("input", () => {
      pwdInput.classList.remove("input-error");
      setAuthError("");
    });
  }

  if (toggleBtn && pwdInput) {
    toggleBtn.addEventListener("click", () => {
      const isPwd = pwdInput.type === "password";
      pwdInput.type = isPwd ? "text" : "password";
      toggleBtn.title = isPwd ? "Ẩn mật khẩu" : "Hiện mật khẩu";
      if (eyeIcon) {
        eyeIcon.innerHTML = isPwd
          ? `<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line>`
          : `<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>`;
      }
    });
  }

  if (logoutBtn) {
    logoutBtn.addEventListener("click", handleAdminLogout);
  }
}

async function loadDriveStatus() {
  const label = document.getElementById("driveStatus");
  const accountEl = document.getElementById("driveAccount");
  const message = document.getElementById("driveMessage");
  try {
    const res = await authFetch("/api/v1/admin/drive/status");
    if (!res.ok) throw new Error("Không đọc được trạng thái Drive.");
    const data = await res.json();
    const connected = data.connected;
    label.textContent = connected ? "Đã kết nối" : data.status === "invalid" ? "Kết nối cần hỗ trợ" : data.google_email ? "Thiếu cấu hình" : "Chưa kết nối";
    label.className = "drive-status " + (connected ? "is-connected" : data.status === "invalid" || data.google_email ? "is-error" : "");
    accountEl.textContent = data.google_email ? `Gmail nhận file: ${data.google_email}` : "Chưa có Gmail nhận file tư vấn.";
    const notices = [];
    if (!data.configured && !data.google_email) notices.push("Cần cấu hình Google OAuth trên máy chủ trước khi kết nối.");
    if (data.status === "invalid") notices.push("Kết nối hiện không ghi được; cần kiểm tra quyền Google trên máy chủ.");
    if (data.pending_exports > 0) notices.push(`Đang chờ xuất: ${data.pending_exports} phiên.`);
    if (data.last_sync_error) notices.push("Có phiên xuất lỗi; hệ thống đang thử lại.");
    message.textContent = notices.join(" ");
    if (driveRedirectOutcome) {
      message.textContent = driveRedirectOutcome === "connected" ? "Đã kết nối Google Drive." : "Kết nối Google Drive chưa hoàn tất. Vui lòng thử lại.";
      driveRedirectOutcome = null;
    }
    document.getElementById("driveConnectActions").hidden = !data.can_connect;
  } catch (err) {
    label.textContent = "Không thể kiểm tra";
    label.className = "drive-status is-error";
    accountEl.textContent = "";
    message.textContent = err.message || "Vui lòng thử lại.";
  }
}

function initDriveAdmin() {
  document.getElementById("driveConnectBtn")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const res = await authFetch("/api/v1/admin/drive/oauth/start", { method: "POST" });
      const data = await res.json();
      if (!res.ok || !data.authorization_url) throw new Error(data.detail || "Không thể bắt đầu kết nối Google.");
      window.location.assign(data.authorization_url);
    } catch (err) {
      document.getElementById("driveMessage").textContent = err.message;
      button.disabled = false;
    }
  });
  const result = new URLSearchParams(window.location.search).get("drive");
  if (result === "connected" || result === "error") {
    driveRedirectOutcome = result;
    window.history.replaceState({}, "", "/admin#integrations");
  }
}

let brandSyncPollTimer = null;
let brandSyncWasRunning = false;

const BRAND_SYNC_PHASE_LABELS = {
  idle: "Sẵn sàng đồng bộ",
  fetching: "Đang đọc Rentzy API",
  catalog_discovery: "Đang kiểm tra brand trong catalog",
  persisting: "Đang ghi PostgreSQL",
  complete: "Đồng bộ hoàn tất",
  interrupted: "Tiến trình trước đã bị gián đoạn",
  error: "Đồng bộ gặp lỗi"
};

function renderBrandSyncStatus(status) {
  const syncBtn = document.getElementById("btnSyncBrands");
  if (!syncBtn) return status;
  const running = Boolean(status.running);
  const phase = status.phase || "idle";
  const processed = Number(status.brands_processed || 0);
  const total = Number(status.brands_total || status.registry_brands_total || 0);
  const phaseLabel = BRAND_SYNC_PHASE_LABELS[phase] || phase;
  syncBtn.disabled = running;
  syncBtn.textContent = running
    ? "Đang đồng bộ..."
    : "Đồng bộ thương hiệu";
  syncBtn.title = running
    ? `${phaseLabel}: ${processed.toLocaleString("vi-VN")}/${total.toLocaleString("vi-VN")} thương hiệu`
    : `${phaseLabel}. Registry hiện có ${Number(status.registry_brands_total || 0).toLocaleString("vi-VN")} thương hiệu.`;
  document.getElementById("brandSyncSummary").textContent = running
    ? `${phaseLabel}: ${processed.toLocaleString("vi-VN")}/${total.toLocaleString("vi-VN")} thương hiệu${phase === "catalog_discovery" ? ` · Đã quét ${formatCatalogNumber(status.catalog_products_scanned)} sản phẩm` : ""} · ${formatSyncElapsed(status.started_at)} · ${formatSyncRss(status.rss_mb)}.`
    : `${phaseLabel}. Registry hiện có ${Number(status.registry_brands_total || 0).toLocaleString("vi-VN")} thương hiệu.`;

  if (brandSyncWasRunning && !running) {
    if (status.status === "complete") {
      showToast(
        `Đồng bộ thương hiệu hoàn tất: ${Number(status.registry_brands_total || status.brands_total || 0).toLocaleString("vi-VN")} brand.`,
        "success"
      );
    } else if (status.status === "interrupted") {
      showToast("Tiến trình đồng bộ trước đã bị gián đoạn. Bạn có thể chạy lại an toàn.", "error");
    } else if (status.status === "error") {
      showToast("Lỗi đồng bộ thương hiệu: " + (status.last_error || "Không xác định"), "error");
    }
  }
  brandSyncWasRunning = running;
  return status;
}

async function loadBrandSyncStatus({ silent = false } = {}) {
  if (!isAdminViewActive("brands")) return null;
  try {
    const res = await authFetch("/api/v1/knowledge/sync-brands/status");
    if (!res.ok) throw new Error("Không thể tải trạng thái đồng bộ thương hiệu");
    const status = renderBrandSyncStatus(await res.json());
    stopBrandSyncPolling();
    if (isAdminViewActive("brands") && status.running) {
      brandSyncPollTimer = window.setTimeout(() => loadBrandSyncStatus({ silent: true }), 2000);
    }
    return status;
  } catch (err) {
    if (!silent) showToast(err.message || String(err), "error");
    return null;
  }
}

function stopBrandSyncPolling() {
  if (!brandSyncPollTimer) return;
  window.clearTimeout(brandSyncPollTimer);
  brandSyncPollTimer = null;
}

function initBrandSyncListener() {
  const syncBtn = document.getElementById("btnSyncBrands");
  if (!syncBtn) return;

  syncBtn.addEventListener("click", async () => {
    if (syncBtn.disabled) return;
    syncBtn.disabled = true;
    syncBtn.textContent = "Đang đồng bộ...";
    try {
      const res = await authFetch("/api/v1/knowledge/sync-brands", {
        method: "POST"
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Không thể đồng bộ thương hiệu");
      }
      if (data.accepted === false && data.reason === "sync_already_running") {
        showToast("Tiến trình đồng bộ thương hiệu đang chạy.", "info");
      } else if (data.accepted === false && data.reason === "other_sync_running") {
        showToast(`Đang đồng bộ ${data.active_sync || "dữ liệu khác"}. Hãy đợi hoàn tất rồi thử lại.`, "info");
      } else {
        showToast(data.message || "Đã bắt đầu đồng bộ thương hiệu.", "info");
      }
      brandSyncWasRunning = true;
      window.setTimeout(() => loadBrandSyncStatus({ silent: true }), 300);
    } catch (err) {
      showToast("Lỗi đồng bộ thương hiệu: " + (err.message || err), "error");
      syncBtn.disabled = false;
      syncBtn.textContent = "Đồng bộ thương hiệu";
    }
  });
}

/* ============================================================
   RENTZY VISUAL CATALOG SYNC
   ============================================================ */

const CATALOG_PHASE_LABELS = {
  idle: "Sẵn sàng",
  catalog_listing: "Đang đọc danh sách sản phẩm Rentzy",
  product_enrichment: "Đang tải chi tiết sản phẩm",
  image_fingerprinting: "Đang tải và tạo fingerprint ảnh",
  database_update: "Đang cập nhật PostgreSQL",
  cache_reload: "Đang nạp lại cache nhận diện",
  complete: "Đồng bộ hoàn tất",
  error: "Đồng bộ gặp lỗi"
};

function formatCatalogNumber(value) {
  return Number(value ?? 0).toLocaleString("vi-VN");
}

function formatCatalogDate(value) {
  if (!value) return "--";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "--" : date.toLocaleString("vi-VN");
}

function formatSyncElapsed(startedAt, finishedAt) {
  if (!startedAt) return "--";
  const start = new Date(startedAt).getTime();
  const end = finishedAt ? new Date(finishedAt).getTime() : Date.now();
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "--";
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  return seconds >= 60 ? `${Math.floor(seconds / 60)} phút ${seconds % 60} giây` : `${seconds} giây`;
}

function formatSyncRss(value) {
  return Number.isFinite(Number(value)) && value != null
    ? `${Number(value).toFixed(0)} MB RAM`
    : "RAM chưa đo được";
}

function catalogProgressPercent(status) {
  const phase = status.phase || "idle";
  const ratio = (processed, total) => {
    const safeTotal = Number(total || 0);
    const safeProcessed = Number(processed || 0);
    if (safeTotal <= 0) return 0;
    return Math.max(0, Math.min(1, safeProcessed / safeTotal));
  };

  if (phase === "catalog_listing" || phase === "cache_reload") return null;
  if (phase === "product_enrichment") {
    return null;
  }
  if (phase === "image_fingerprinting") {
    return Math.round(ratio(status.images_processed, status.images_total) * 100);
  }
  if (phase === "database_update") {
    return status.database_batches_total
      ? Math.round(ratio(status.database_batches_processed, status.database_batches_total) * 100)
      : null;
  }
  if (phase === "complete") return 100;
  return null;
}

function renderCatalogSyncStatus(status) {
  const running = Boolean(status.running);
  const phase = status.phase || "idle";
  const result = status.last_result || {};
  const cache = status.cache || {};
  const hasError = Boolean(status.last_error) || phase === "error";
  const badge = document.getElementById("catalogSyncBadge");
  const progress = document.getElementById("catalogSyncProgress");
  const progressbar = document.getElementById("catalogSyncProgressbar");
  const progressFill = document.getElementById("catalogSyncProgressFill");
  const percentEl = document.getElementById("catalogSyncPercent");
  const phaseEl = document.getElementById("catalogSyncPhase");
  const messageEl = document.getElementById("catalogSyncMessage");
  const syncBtn = document.getElementById("btnCatalogSync");
  const forceBtn = document.getElementById("btnCatalogForceSync");

  if (badge) {
    badge.className = "catalog-status-badge";
    if (running) {
      badge.classList.add("is-running");
      badge.textContent = "Đang đồng bộ";
    } else if (hasError) {
      badge.classList.add("is-error");
      badge.textContent = "Có lỗi";
    } else if (cache.memory_limited) {
      badge.classList.add("is-paused");
      badge.textContent = "Giới hạn RAM";
    } else if (phase === "complete" || Number(cache.fingerprint_count || 0) > 0) {
      badge.classList.add("is-success");
      badge.textContent = "Sẵn sàng";
    } else {
      badge.classList.add("is-idle");
      badge.textContent = "Chưa có dữ liệu";
    }
  }

  const percent = catalogProgressPercent(status);
  if (progress) progress.hidden = !running;
  if (progressFill) progressFill.style.width = `${percent ?? 0}%`;
  if (percentEl) percentEl.textContent = percent == null ? "Đang xử lý" : `${percent.toLocaleString("vi-VN")}%`;
  if (progressbar) {
    if (percent == null) progressbar.removeAttribute("aria-valuenow");
    else progressbar.setAttribute("aria-valuenow", String(percent));
    progressbar.setAttribute("aria-valuetext", CATALOG_PHASE_LABELS[phase] || phase);
  }
  if (phaseEl) phaseEl.textContent = CATALOG_PHASE_LABELS[phase] || phase;
  if (syncBtn) syncBtn.disabled = running;
  if (forceBtn) forceBtn.disabled = running;

  const metrics = {
    catalogProductCount: cache.product_count,
    catalogFingerprintCount: cache.fingerprint_count,
    catalogProductsSeen: running ? status.products_processed : result.products_seen,
    catalogImagesSeen: running ? status.images_total : result.images_seen,
    catalogImagesDownloaded: running ? status.images_succeeded : result.images_downloaded,
    catalogFailedImages: running ? status.images_failed : result.failed_images
  };
  Object.entries(metrics).forEach(([id, value]) => {
    const element = document.getElementById(id);
    if (element) element.textContent = value == null ? "--" : formatCatalogNumber(value);
  });

  if (messageEl) {
    messageEl.classList.toggle("is-error", hasError);
    if (hasError) {
      messageEl.textContent = `Lỗi gần nhất: ${status.last_error || "Không xác định"}`;
    } else if (running) {
      const productTotal = phase === "product_enrichment" ? status.products_enrichment_total : status.products_total;
      const productProgress = `${formatCatalogNumber(status.products_processed)}/${formatCatalogNumber(productTotal)}`;
      const imageProgress = `${formatCatalogNumber(status.images_processed)}/${formatCatalogNumber(status.images_total)}`;
      const listingProgress = phase === "catalog_listing" ? ` · Trang ${formatCatalogNumber(status.catalog_pages_processed)}` : "";
      const databaseProgress = phase === "database_update"
        ? ` · Batch PostgreSQL ${formatCatalogNumber(status.database_batches_processed)}/${formatCatalogNumber(status.database_batches_total)}`
        : "";
      messageEl.textContent = `${CATALOG_PHASE_LABELS[phase] || phase} (${formatSyncElapsed(status.phase_started_at)})${listingProgress} · Sản phẩm ${productProgress} · Ảnh ${imageProgress} · Bỏ qua ${formatCatalogNumber(status.images_skipped)}${databaseProgress} · Tổng ${formatSyncElapsed(status.last_started_at)} · ${formatSyncRss(status.rss_mb)}`;
    } else if (result.success) {
      messageEl.textContent = cache.memory_limited
        ? "Đã lưu catalog. Cache fingerprint tạm ngừng để tránh vượt RAM; tìm ảnh vẫn dùng embedding."
        : `Hoàn tất: thêm ${formatCatalogNumber(result.inserted)} và cập nhật ${formatCatalogNumber(result.updated)} fingerprint · ${formatSyncElapsed(status.last_started_at, status.last_finished_at)}.`;
    } else {
      messageEl.textContent = "Catalog chưa được đồng bộ. Hãy chạy đồng bộ incremental lần đầu.";
    }
  }

  const lastRunEl = document.getElementById("catalogSyncLastRun");
  if (lastRunEl) {
    lastRunEl.textContent = `Lần chạy gần nhất: ${formatCatalogDate(status.last_finished_at || status.last_started_at)}`;
  }

  if (running) startCatalogSyncPolling();
  else stopCatalogSyncPolling();
}

async function loadCatalogSyncStatus({ silent = false } = {}) {
  if (!isAdminViewActive("catalog-images")) return null;
  try {
    const res = await authFetch(`${PRODUCT_API_BASE}/catalog-sync-status`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Không thể tải trạng thái catalog");
    renderCatalogSyncStatus(data);
    return data;
  } catch (err) {
    stopCatalogSyncPolling();
    if (!silent) showToast("Không thể tải trạng thái catalog: " + (err.message || err), "error");
    return null;
  }
}

function startCatalogSyncPolling() {
  if (!isAdminViewActive("catalog-images")) return;
  if (catalogSyncPollTimer) return;
  catalogSyncPollTimer = window.setInterval(() => {
    loadCatalogSyncStatus({ silent: true });
  }, 5000);
}

function stopCatalogSyncPolling() {
  if (!catalogSyncPollTimer) return;
  window.clearInterval(catalogSyncPollTimer);
  catalogSyncPollTimer = null;
}

async function startCatalogSync(forceRefresh = false) {
  if (forceRefresh) {
    const confirmed = window.confirm(
      "Làm mới toàn bộ sẽ tải lại tất cả ảnh catalog và có thể mất nhiều thời gian. Bạn có chắc muốn tiếp tục?"
    );
    if (!confirmed) return;
  }

  const syncBtn = document.getElementById("btnCatalogSync");
  const forceBtn = document.getElementById("btnCatalogForceSync");
  if (syncBtn) syncBtn.disabled = true;
  if (forceBtn) forceBtn.disabled = true;

  try {
    const query = forceRefresh ? "?force_refresh=true" : "";
    const res = await authFetch(`${PRODUCT_API_BASE}/catalog-sync${query}`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || data.accepted === false) {
      if (data.reason === "sync_already_running") {
        showToast("Catalog đang được đồng bộ ở một tiến trình khác.", "info");
        renderCatalogSyncStatus(data);
        return;
      }
      if (data.reason === "other_sync_running") {
        showToast(`Đang đồng bộ ${data.active_sync || "dữ liệu khác"}. Hãy đợi hoàn tất rồi thử lại.`, "info");
        if (syncBtn) syncBtn.disabled = false;
        if (forceBtn) forceBtn.disabled = false;
        return;
      }
      throw new Error(data.detail || data.message || "Không thể bắt đầu đồng bộ catalog");
    }
    showToast(forceRefresh ? "Đã bắt đầu làm mới toàn bộ catalog." : "Đã bắt đầu đồng bộ catalog.", "success");
    startCatalogSyncPolling();
    window.setTimeout(() => loadCatalogSyncStatus({ silent: true }), 500);
  } catch (err) {
    showToast("Lỗi đồng bộ catalog: " + (err.message || err), "error");
    if (syncBtn) syncBtn.disabled = false;
    if (forceBtn) forceBtn.disabled = false;
  }
}

function initCatalogSyncListeners() {
  document.getElementById("btnCatalogSync")?.addEventListener("click", () => startCatalogSync(false));
  document.getElementById("btnCatalogForceSync")?.addEventListener("click", () => startCatalogSync(true));
  document.getElementById("btnCatalogRefreshStatus")?.addEventListener("click", async () => {
    const data = await loadCatalogSyncStatus();
    if (data) showToast("Đã cập nhật trạng thái catalog.", "info");
  });
}

const CATALOG_VISUAL_PHASE_LABELS = {
  embedding_catalog: "Đang tạo embedding cho ảnh mới",
  loading_matrix: "Đang nạp ma trận tìm kiếm",
  idle: "Sẵn sàng",
  preparing: "Đang đọc catalog",
  paused_quota: "Tạm dừng do hết quota embedding",
  complete: "Catalog retrieval hoàn tất",
  error: "Catalog retrieval gặp lỗi"
};

function catalogVisualProgressPercent(status) {
  if (status.phase === "complete") return 100;
  if (status.phase === "loading_matrix" || status.phase === "preparing") return null;
  const total = Number(status.images_total || 0);
  const processed = Number(status.images_processed || 0);
  if (total <= 0) return null;
  return Math.max(0, Math.min(100, Math.round((processed / total) * 100)));
}

function renderCatalogVisualSyncStatus(status) {
  const running = Boolean(status.running);
  const phase = status.phase || "idle";
  const pausedQuota = phase === "paused_quota";
  const result = status.last_result || {};
  const hasError = Boolean(status.last_error) || phase === "error";
  const badge = document.getElementById("catalogVisualSyncBadge");
  const progress = document.getElementById("catalogVisualSyncProgress");
  const progressbar = document.getElementById("catalogVisualSyncProgressbar");
  const fill = document.getElementById("catalogVisualSyncProgressFill");
  const percentEl = document.getElementById("catalogVisualSyncPercent");
  const phaseEl = document.getElementById("catalogVisualSyncPhase");
  const messageEl = document.getElementById("catalogVisualSyncMessage");
  const syncBtn = document.getElementById("btnCatalogVisualSync");

  if (badge) {
    badge.className = "catalog-status-badge";
    if (running) {
      badge.classList.add("is-running");
      badge.textContent = "Đang đồng bộ";
    } else if (pausedQuota) {
      badge.classList.add("is-paused");
      badge.textContent = "Tạm dừng quota";
    } else if (hasError) {
      badge.classList.add("is-error");
      badge.textContent = "Có lỗi";
    } else if (Boolean(status.ready)) {
      badge.classList.add("is-success");
      badge.textContent = "Sẵn sàng";
    } else {
      badge.classList.add("is-idle");
      badge.textContent = "Chưa có dữ liệu";
    }
  }

  const percent = catalogVisualProgressPercent(status);
  if (progress) progress.hidden = !(running || pausedQuota);
  if (fill) fill.style.width = `${percent ?? 0}%`;
  if (percentEl) percentEl.textContent = percent == null ? "Đang xử lý" : `${percent}%`;
  if (progressbar) {
    if (percent == null) progressbar.removeAttribute("aria-valuenow");
    else progressbar.setAttribute("aria-valuenow", String(percent));
    progressbar.setAttribute("aria-valuetext", CATALOG_VISUAL_PHASE_LABELS[phase] || phase);
  }
  if (phaseEl) phaseEl.textContent = CATALOG_VISUAL_PHASE_LABELS[phase] || phase;
  if (syncBtn) syncBtn.disabled = running;

  const metrics = {
    catalogVisualPointsCount: status.matrix_vectors,
    catalogVisualImagesTotal: status.images_total,
    catalogVisualImagesProcessed: status.images_processed,
    catalogVisualImagesEmbedded: running ? status.images_embedded : result.images_embedded,
    catalogVisualImagesSkipped: status.images_cached,
    catalogVisualImagesFailed: running ? status.images_failed : result.images_failed
  };
  Object.entries(metrics).forEach(([id, value]) => {
    const element = document.getElementById(id);
    if (element) element.textContent = value == null ? "--" : formatCatalogNumber(value);
  });

  if (messageEl) {
    messageEl.classList.toggle("is-error", hasError);
    if (hasError) {
      messageEl.textContent = `Lỗi gần nhất: ${status.last_error || "Không xác định"}`;
    } else if (running) {
      messageEl.textContent = `${CATALOG_VISUAL_PHASE_LABELS[phase] || phase} (${formatSyncElapsed(status.phase_started_at)}) · Ảnh ${formatCatalogNumber(status.images_processed)}/${formatCatalogNumber(status.images_total)} · Đã có vector ${formatCatalogNumber(status.images_cached)} · Tổng ${formatSyncElapsed(status.last_started_at)} · ${formatSyncRss(status.rss_mb)}`;
    } else if (pausedQuota) {
      const resumeText = status.resume_after
        ? ` Có thể thử tiếp sau ${formatCatalogDate(status.resume_after)}.`
        : " Hãy chạy lại sau khi quota được cấp lại hoặc sau khi đổi API key và restart server.";
      messageEl.textContent = `Đã lưu ${formatCatalogNumber(status.matrix_vectors)} embedding. Còn ${formatCatalogNumber(status.images_remaining)} ảnh chưa xử lý.${resumeText}`;
    } else if (result.success) {
      messageEl.textContent = `Hoàn tất: ${formatCatalogNumber(result.matrix_products)}/${formatCatalogNumber(result.catalog_products)} sản phẩm, embed mới ${formatCatalogNumber(result.images_embedded)}, lỗi ${formatCatalogNumber(result.images_failed)}.`;
    } else {
      messageEl.textContent = "Chưa có catalog retrieval matrix. Hãy chạy đồng bộ incremental lần đầu.";
    }
  }

  const lastRun = document.getElementById("catalogVisualSyncLastRun");
  if (lastRun) lastRun.textContent = `Lần chạy gần nhất: ${formatCatalogDate(status.last_finished_at || status.last_started_at)}`;
  if (running) startCatalogVisualSyncPolling();
  else stopCatalogVisualSyncPolling();
}

async function loadCatalogVisualSyncStatus({ silent = false } = {}) {
  if (!isAdminViewActive("visual-retrieval")) return null;
  try {
    const res = await authFetch(`${PRODUCT_API_BASE}/catalog-visual-sync-status`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Không thể tải trạng thái catalog retrieval");
    renderCatalogVisualSyncStatus(data);
    return data;
  } catch (err) {
    stopCatalogVisualSyncPolling();
    if (!silent) showToast("Không thể tải catalog retrieval: " + (err.message || err), "error");
    return null;
  }
}

function startCatalogVisualSyncPolling() {
  if (!isAdminViewActive("visual-retrieval")) return;
  if (catalogVisualSyncPollTimer) return;
  catalogVisualSyncPollTimer = window.setInterval(() => loadCatalogVisualSyncStatus({ silent: true }), 5000);
}

function stopCatalogVisualSyncPolling() {
  if (!catalogVisualSyncPollTimer) return;
  window.clearInterval(catalogVisualSyncPollTimer);
  catalogVisualSyncPollTimer = null;
}

async function startCatalogVisualSync() {
  const syncBtn = document.getElementById("btnCatalogVisualSync");
  if (syncBtn) syncBtn.disabled = true;
  try {
    const res = await authFetch(`${PRODUCT_API_BASE}/catalog-visual-sync`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || data.accepted === false) {
      if (data.reason === "sync_already_running") {
        renderCatalogVisualSyncStatus(data);
        showToast("Catalog retrieval đang được đồng bộ.", "info");
        return;
      }
      if (data.reason === "other_sync_running") {
        showToast(`Đang đồng bộ ${data.active_sync || "dữ liệu khác"}. Hãy đợi hoàn tất rồi thử lại.`, "info");
        if (syncBtn) syncBtn.disabled = false;
        return;
      }
      throw new Error(data.detail || data.message || "Không thể bắt đầu visual sync");
    }
    showToast("Đã bắt đầu đồng bộ catalog retrieval.", "success");
    startCatalogVisualSyncPolling();
    window.setTimeout(() => loadCatalogVisualSyncStatus({ silent: true }), 500);
  } catch (err) {
    showToast("Lỗi visual sync: " + (err.message || err), "error");
    if (syncBtn) syncBtn.disabled = false;
  }
}

function initCatalogVisualSyncListeners() {
  document.getElementById("btnCatalogVisualSync")?.addEventListener("click", () => startCatalogVisualSync());
  document.getElementById("btnCatalogVisualRefreshStatus")?.addEventListener("click", async () => {
    const data = await loadCatalogVisualSyncStatus();
    if (data) showToast("Đã cập nhật trạng thái catalog retrieval.", "info");
  });
}

/* ============================================================
   VISUAL RETRIEVAL BENCHMARK
   ============================================================ */

function benchmarkPercent(value) {
  if (value === null || value === undefined) return "--";
  return `${(Number(value) * 100).toFixed(1)}%`;
}

function renderVisualBenchmark(summary, liveStatus) {
  const latest = summary?.latest_run || null;
  const running = Boolean(liveStatus?.running);
  const total = Number(liveStatus?.total_cases || latest?.total_cases || 0);
  const processed = Number(liveStatus?.processed_cases || latest?.processed_cases || 0);
  const catalogPhase = liveStatus?.phase === "embedding_catalog";
  const progressTotal = catalogPhase ? Number(liveStatus?.catalog_total || 0) : total;
  const progressProcessed = catalogPhase ? Number(liveStatus?.catalog_processed || 0) : processed;
  const progress = progressTotal > 0 ? Math.min(100, Math.round((progressProcessed / progressTotal) * 100)) : 0;
  const metrics = liveStatus?.last_metrics || latest?.metrics || null;
  const badge = document.getElementById("visualBenchmarkBadge");
  const progressWrap = document.getElementById("visualBenchmarkProgress");
  const progressbar = document.getElementById("visualBenchmarkProgressbar");
  const runBtn = document.getElementById("btnRunFingerprintBenchmark");
  const geminiBtn = document.getElementById("btnRunGeminiBenchmark");

  document.getElementById("visualBenchmarkCaseCount").textContent = formatCatalogNumber(summary?.active_cases || 0);
  document.getElementById("visualBenchmarkTop1").textContent = benchmarkPercent(metrics?.top1_accuracy);
  document.getElementById("visualBenchmarkTop5").textContent = benchmarkPercent(metrics?.top5_recall);
  document.getElementById("visualBenchmarkBrand").textContent = benchmarkPercent(metrics?.brand_accuracy);
  document.getElementById("visualBenchmarkExact").textContent = benchmarkPercent(metrics?.exact_precision);
  document.getElementById("visualBenchmarkP95").textContent = metrics ? `${Number(metrics.latency_ms_p95 || 0).toFixed(0)} ms` : "--";

  if (badge) {
    badge.className = `catalog-status-badge ${running ? "is-running" : latest?.status === "complete" ? "is-ready" : latest?.status === "error" ? "is-error" : "is-idle"}`;
    badge.textContent = running ? "Đang chạy" : latest?.status === "complete" ? "Đã có baseline" : latest?.status === "error" ? "Có lỗi" : "Chưa chạy";
  }
  if (runBtn) runBtn.disabled = running || Number(summary?.active_cases || 0) === 0;
  if (geminiBtn) geminiBtn.disabled = running || Number(summary?.active_cases || 0) === 0;
  if (progressWrap) progressWrap.hidden = !running;
  document.getElementById("visualBenchmarkPercent").textContent = `${progress}%`;
  document.getElementById("visualBenchmarkProgressFill").style.width = `${progress}%`;
  document.getElementById("visualBenchmarkPhase").textContent = catalogPhase
    ? `Đang tạo catalog embedding: ${formatCatalogNumber(progressProcessed)}/${formatCatalogNumber(progressTotal)} ảnh, lỗi ${formatCatalogNumber(liveStatus?.catalog_failed || 0)}`
    : `Đã xử lý ${formatCatalogNumber(processed)}/${formatCatalogNumber(total)} case`;
  if (progressbar) progressbar.setAttribute("aria-valuenow", String(progress));

  const message = liveStatus?.last_error || latest?.error;
  document.getElementById("visualBenchmarkMessage").textContent = message
    ? `Lỗi: ${message}`
    : metrics
      ? `${latest?.retriever_name || liveStatus?.retriever_name || "fingerprint"}: ${formatCatalogNumber(metrics.cases_successful)} case thành công, ${formatCatalogNumber(metrics.cases_failed)} case lỗi; cache ${formatCatalogNumber(metrics.embedding_cache_hits || 0)} hit/${formatCatalogNumber(metrics.embedding_cache_misses || 0)} miss.`
      : "Hãy tạo case có nhãn trước khi chạy baseline.";
  document.getElementById("visualBenchmarkLastRun").textContent = `Lần chạy gần nhất: ${formatCatalogDate(latest?.finished_at || latest?.started_at)}`;

  if (running) startVisualBenchmarkPolling();
  else stopVisualBenchmarkPolling();
}

function renderVisualBenchmarkCases(cases) {
  const list = document.getElementById("visualBenchmarkCaseList");
  if (!list) return;
  list.replaceChildren();
  if (!cases.length) {
    const empty = document.createElement("span");
    empty.textContent = "Chưa có case. Có thể tạo từ catalog hoặc thêm thủ công.";
    list.appendChild(empty);
    return;
  }
  cases.forEach((item) => {
    const row = document.createElement("div");
    row.className = "benchmark-case-row";
    const link = document.createElement("a");
    link.href = item.query_image_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = item.query_image_url;
    link.title = item.query_image_url;
    const product = document.createElement("span");
    product.textContent = item.expected_product_id || "NO MATCH";
    const type = document.createElement("span");
    type.textContent = item.case_type;
    row.append(link, product, type);
    list.appendChild(row);
  });
}

async function loadVisualBenchmark({ silent = false } = {}) {
  if (!isAdminViewActive("visual-benchmark")) return null;
  try {
    const [summaryRes, statusRes, casesRes] = await Promise.all([
      authFetch(`${VISUAL_EVAL_API_BASE}/summary`),
      authFetch(`${VISUAL_EVAL_API_BASE}/status`),
      authFetch(`${VISUAL_EVAL_API_BASE}/cases?limit=30`)
    ]);
    if (!summaryRes.ok || !statusRes.ok || !casesRes.ok) throw new Error("Không thể tải visual benchmark");
    const [summary, status, cases] = await Promise.all([
      summaryRes.json(),
      statusRes.json(),
      casesRes.json()
    ]);
    renderVisualBenchmark(summary, status);
    renderVisualBenchmarkCases(cases);
    return { summary, status, cases };
  } catch (err) {
    if (!silent) showToast("Không thể tải visual benchmark: " + (err.message || err), "error");
    return null;
  }
}

function startVisualBenchmarkPolling() {
  if (!isAdminViewActive("visual-benchmark")) return;
  if (visualBenchmarkPollTimer) return;
  visualBenchmarkPollTimer = window.setInterval(() => loadVisualBenchmark({ silent: true }), 2500);
}

function stopVisualBenchmarkPolling() {
  if (!visualBenchmarkPollTimer) return;
  window.clearInterval(visualBenchmarkPollTimer);
  visualBenchmarkPollTimer = null;
}

async function seedVisualBenchmarkCases() {
  const button = document.getElementById("btnSeedBenchmarkCases");
  if (button) button.disabled = true;
  try {
    const res = await authFetch(`${VISUAL_EVAL_API_BASE}/cases/seed-catalog?product_limit=100&images_per_product=1`, { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Không thể tạo benchmark case");
    showToast(`Đã tạo ${formatCatalogNumber(data.cases_created)} case, bỏ qua ${formatCatalogNumber(data.duplicates_skipped)} ảnh trùng.`, "success");
    await loadVisualBenchmark({ silent: true });
  } catch (err) {
    showToast("Lỗi tạo benchmark case: " + (err.message || err), "error");
  } finally {
    if (button) button.disabled = false;
  }
}

async function runFingerprintBenchmark() {
  const button = document.getElementById("btnRunFingerprintBenchmark");
  if (button) button.disabled = true;
  try {
    const res = await authFetch(`${VISUAL_EVAL_API_BASE}/runs?retriever_name=fingerprint`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || data.accepted === false) throw new Error(data.detail || data.reason || "Không thể chạy benchmark");
    showToast("Đã bắt đầu baseline fingerprint.", "success");
    startVisualBenchmarkPolling();
    window.setTimeout(() => loadVisualBenchmark({ silent: true }), 400);
  } catch (err) {
    showToast("Lỗi chạy benchmark: " + (err.message || err), "error");
    if (button) button.disabled = false;
  }
}

async function runGeminiBenchmark() {
  const button = document.getElementById("btnRunGeminiBenchmark");
  if (button) button.disabled = true;
  const dimension = Number(document.getElementById("benchmarkGeminiDimension").value || 768);
  const candidatePool = Number(document.getElementById("benchmarkCandidatePool").value || 100);
  const imagesPerProduct = Number(document.getElementById("benchmarkImagesPerProduct").value || 1);
  const params = new URLSearchParams({
    retriever_name: "gemini",
    output_dimensionality: String(dimension),
    candidate_product_limit: String(candidatePool),
    images_per_product: String(imagesPerProduct)
  });
  try {
    const res = await authFetch(`${VISUAL_EVAL_API_BASE}/runs?${params.toString()}`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || data.accepted === false) throw new Error(data.detail || data.reason || "Không thể chạy Gemini benchmark");
    showToast(`Đã bắt đầu Gemini benchmark ${dimension} chiều trên pool ${candidatePool} sản phẩm.`, "success");
    startVisualBenchmarkPolling();
    window.setTimeout(() => loadVisualBenchmark({ silent: true }), 400);
  } catch (err) {
    showToast("Lỗi chạy Gemini benchmark: " + (err.message || err), "error");
    if (button) button.disabled = false;
  }
}

async function addVisualBenchmarkCase(event) {
  event.preventDefault();
  const caseType = document.getElementById("benchmarkCaseType").value;
  const productId = document.getElementById("benchmarkProductId").value.trim();
  if (caseType !== "not_in_catalog" && !productId) {
    showToast("Case này cần Product ID đúng.", "error");
    return;
  }
  const payload = {
    query_image_url: document.getElementById("benchmarkImageUrl").value.trim(),
    expected_product_id: productId || null,
    expected_brand_id: document.getElementById("benchmarkBrandId").value.trim() || null,
    case_type: caseType,
    source: "admin_manual"
  };
  try {
    const res = await authFetch(`${VISUAL_EVAL_API_BASE}/cases`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Không thể thêm benchmark case");
    event.currentTarget.reset();
    showToast("Đã thêm benchmark case.", "success");
    await loadVisualBenchmark({ silent: true });
  } catch (err) {
    showToast("Lỗi thêm benchmark case: " + (err.message || err), "error");
  }
}

function initVisualBenchmarkListeners() {
  document.getElementById("btnSeedBenchmarkCases")?.addEventListener("click", seedVisualBenchmarkCases);
  document.getElementById("btnRunFingerprintBenchmark")?.addEventListener("click", runFingerprintBenchmark);
  document.getElementById("btnRunGeminiBenchmark")?.addEventListener("click", runGeminiBenchmark);
  document.getElementById("btnRefreshBenchmark")?.addEventListener("click", () => loadVisualBenchmark());
  document.getElementById("visualBenchmarkCaseForm")?.addEventListener("submit", addVisualBenchmarkCase);
}

// Initialize on DOM load
document.addEventListener("DOMContentLoaded", async () => {
  initDriveAdmin();
  initAdminNavigation();
  initAdminAuthListeners();
  initBrandSyncListener();
  initCatalogSyncListeners();
  initCatalogVisualSyncListeners();
  initVisualBenchmarkListeners();
  initDropzone();
  initUploadForm();
  initLiveSearch();
  initFilters();
  initModals();
  initCustomSelects();
  initBulkActions();
  initReconcileQdrantListener();

  // Kiểm tra xác thực trước khi tải dữ liệu
  const isAuthed = await checkAdminAuth();
  if (isAuthed) loadActiveAdminView();
});

/* ============================================================
   STATS & METRICS
   ============================================================ */

async function loadStats() {
  if (!isAdminViewActive("overview")) return;
  try {
    const res = await authFetch(`${API_BASE}/stats`);
    if (!res.ok) throw new Error("Không thể tải thống kê");
    const data = await res.json();

    document.getElementById("statTotalDocs").textContent = Number(data.total_documents ?? 0).toLocaleString("vi-VN");
    document.getElementById("statActiveDocs").textContent = Number(data.active_documents ?? 0).toLocaleString("vi-VN");
    document.getElementById("statTotalChunks").textContent = Number(data.total_chunks ?? 0).toLocaleString("vi-VN");
    document.getElementById("statQdrantVectors").textContent = Number(data.qdrant_points_count ?? 0).toLocaleString("vi-VN");
    
    if (data.collection_name) {
      document.getElementById("qdrantColName").textContent = data.collection_name;
    }
  } catch (err) {
    console.error("Error loading stats:", err);
  }
}

/* ============================================================
   DOCUMENTS TABLE
   ============================================================ */

async function loadDocuments({ silent = false, force = false } = {}) {
  if (force) {
    documentsCacheReady = false;
    documentsLoadGeneration += 1;
  }
  if (!isAdminViewActive("documents")) return;
  if (documentsCacheReady) {
    renderDocumentsTable(allDocuments);
    return;
  }
  const generation = ++documentsLoadGeneration;
  const tbody = document.getElementById("documentsTableBody");
  if (!silent) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" style="text-align: center; padding: 40px; color: var(--text-muted);">
          <div class="spinner" style="border-top-color: var(--primary); margin-bottom: 8px;"></div>
          <div>Đang tải danh sách tài liệu...</div>
        </td>
      </tr>
    `;
  }

  try {
    const res = await authFetch(`${API_BASE}/documents`);
    if (!res.ok) throw new Error("Lỗi khi tải danh sách tài liệu");
    const documents = await res.json();
    if (generation !== documentsLoadGeneration || !adminAuthenticated) return;
    allDocuments = documents;
    documentsCacheReady = true;
    
    // Đồng bộ lại danh sách ID đang chọn, bỏ qua ID không còn tồn tại
    const currentIds = new Set(allDocuments.map(d => d.id));
    selectedDocIds.forEach(id => {
      if (!currentIds.has(id)) selectedDocIds.delete(id);
    });
    updateBulkActionBar();

    populateTopicFilterOptions(allDocuments);
    renderDocumentsTable(allDocuments);
  } catch (err) {
    if (generation !== documentsLoadGeneration || !adminAuthenticated) return;
    if (!silent) {
      tbody.innerHTML = `
        <tr>
          <td colspan="8" style="text-align: center; padding: 30px; color: var(--danger);">
            ⚠️ Lỗi tải danh sách: ${err.message}
          </td>
        </tr>
      `;
    }
    showToast("Không thể tải danh sách tài liệu", "error");
  }
}

function populateTopicFilterOptions(docs) {
  const filter = document.getElementById("topicFilter");
  const currentVal = filter.value;
  const topics = Array.from(new Set(docs.map(d => d.topic).filter(Boolean)));

  filter.innerHTML = `<option value="">Tất cả chủ đề (${topics.length})</option>`;
  topics.forEach(t => {
    const opt = document.createElement("option");
    opt.value = t;
    opt.textContent = t;
    if (t === currentVal) opt.selected = true;
    filter.appendChild(opt);
  });

  const wrap = filter.closest(".filter-wrap");
  if (wrap) {
    if (filter.value) {
      wrap.classList.add("has-value");
    } else {
      wrap.classList.remove("has-value");
    }
  }

  syncCustomSelect(filter);
}

function renderDocumentsTable(docs) {
  const tbody = document.getElementById("documentsTableBody");
  const query = (document.getElementById("tableSearchInput").value || "").trim().toLowerCase();
  const topic = document.getElementById("topicFilter").value;
  const status = document.getElementById("statusFilter").value;

  const filtered = docs.filter(d => {
    if (topic && d.topic !== topic) return false;
    if (status && d.status !== status) return false;
    if (!query) return true;
    return (
      (d.title && d.title.toLowerCase().includes(query)) ||
      (d.record_id && d.record_id.toLowerCase().includes(query)) ||
      (d.topic && d.topic.toLowerCase().includes(query))
    );
  });

  const countLabel = document.getElementById("documentCountLabel");
  if (countLabel) countLabel.textContent = `${filtered.length} tài liệu`;

  if (filtered.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" style="text-align: center; padding: 40px; color: var(--text-muted);">
          Không tìm thấy tài liệu phù hợp.
        </td>
      </tr>
    `;
    syncSelectAllState();
    return;
  }

  tbody.innerHTML = filtered.map(d => {
    const isActive = d.status === "active";
    const statusClass = isActive ? "active" : "inactive";
    const statusText = isActive ? "Active" : "Inactive";
    const toggleTarget = isActive ? "inactive" : "active";
    const toggleIcon = isActive ? "⏸ Tạm ngưng" : "▶ Kích hoạt";
    const isChecked = selectedDocIds.has(d.id);
    const rowClass = isChecked ? "row-selected" : "";

    return `
      <tr class="${rowClass}" data-doc-id="${d.id}">
        <td class="checkbox-cell">
          <input type="checkbox" class="doc-row-checkbox" value="${d.id}" data-title="${escapeHtml(d.title)}" ${isChecked ? "checked" : ""} aria-label="Chọn tài liệu ${escapeHtml(d.title)}" />
        </td>
        <td class="doc-title-cell">
          <div class="doc-title-text" title="${escapeHtml(d.title)}">${escapeHtml(d.title)}</div>
          <div class="doc-record-id">ID: ${escapeHtml(d.record_id || String(d.id || "").substring(0, 8))}</div>
        </td>
        <td>
          <div style="font-weight: 600;">${escapeHtml(d.topic || "Chính sách")}</div>
          <div style="font-size: 11px; color: var(--text-muted);">${escapeHtml(d.sub_topic || "")}</div>
        </td>
        <td>
          <span class="badge-chunks">${d.total_chunks || 0} chunks</span>
          ${d.total_assets ? `<span class="badge-chunks badge-assets" title="Ảnh đính kèm lưu trong DB">🖼 ${d.total_assets}</span>` : ""}
        </td>
        <td>
          <span class="status-badge ${statusClass}">
            <span style="display:inline-block; width:6px; height:6px; border-radius:50%; background:currentColor;"></span>
            ${statusText}
          </span>
        </td>
        <td>v${escapeHtml(d.version || "1.0")}</td>
        <td style="color: var(--text-muted); font-size: 12px;">${escapeHtml(d.updated_at || "")}</td>
        <td>
          <div class="table-actions" style="justify-content: flex-end;">
            <button class="action-btn btn-inspect" onclick="inspectDocument('${d.id}')" title="Xem phân đoạn Chunks & Metadata">
              🔍 Chunks
            </button>
            <button class="action-btn btn-edit" onclick="openEditDocument('${d.id}')" title="Chỉnh sửa và Tự động Re-embed">
              ✏️ Sửa
            </button>
            <button class="action-btn btn-toggle" onclick="toggleDocumentStatus('${d.id}', '${toggleTarget}', this)" title="Bật/Tắt hiệu lực tài liệu">
              ${toggleIcon}
            </button>
            <button class="action-btn btn-delete" title="Xóa tài liệu và Vector trên Qdrant">
              🗑
            </button>
          </div>
        </td>
      </tr>
    `;
  }).join("");

  tbody.querySelectorAll(".btn-delete").forEach((button, index) => {
    const doc = filtered[index];
    button.addEventListener("click", () => deleteDocument(doc.id, doc.title, button));
  });

  // Gắn sự kiện chọn cho từng checkbox dòng
  tbody.querySelectorAll(".doc-row-checkbox").forEach(cb => {
    cb.addEventListener("change", (e) => {
      const docId = e.target.value;
      const tr = e.target.closest("tr");
      if (e.target.checked) {
        selectedDocIds.add(docId);
        if (tr) tr.classList.add("row-selected");
      } else {
        selectedDocIds.delete(docId);
        if (tr) tr.classList.remove("row-selected");
      }
      syncSelectAllState();
      updateBulkActionBar();
    });
  });

  syncSelectAllState();
  updateBulkActionBar();
}

/* ============================================================
   STATUS TOGGLE & DELETE
   ============================================================ */

async function reconcileQdrantWithDb() {
  const btn = document.getElementById("btnReconcileQdrant");
  const originalText = btn ? btn.textContent : "↻ Đồng bộ Qdrant";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Đang đồng bộ...";
  }
  try {
    const res = await authFetch(`${API_BASE}/reconcile-qdrant`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Không thể đồng bộ Qdrant");
    showToast(data.message || "Đã đồng bộ Qdrant với cơ sở dữ liệu.", "success");
    loadStats();
    await loadDocuments({ silent: true, force: true });
  } catch (err) {
    showToast("Lỗi đồng bộ Qdrant: " + (err.message || err), "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = originalText;
    }
  }
}

function initReconcileQdrantListener() {
  document.getElementById("btnReconcileQdrant")?.addEventListener("click", reconcileQdrantWithDb);
}

async function toggleDocumentStatus(docId, newStatus, btnEl) {
  const originalHtml = btnEl ? btnEl.innerHTML : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.innerHTML = `<span class="spinner-inline"></span>`;
  }

  try {
    const res = await authFetch(`${API_BASE}/documents/${docId}/status?new_status=${newStatus}`, {
      method: "PUT"
    });
    if (!res.ok) throw new Error("Không thể cập nhật trạng thái");

    showToast(`Đã chuyển trạng thái sang "${newStatus}"`, "success");
    loadStats();
    await loadDocuments({ silent: true, force: true });
  } catch (err) {
    showToast(`Lỗi: ${err.message}`, "error");
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.innerHTML = originalHtml;
    }
  }
}

async function deleteDocument(docId, docTitle, btnEl) {
  const confirmMsg = `Bạn có chắc chắn muốn xóa vĩnh viễn tài liệu:\n\n"${docTitle}"?\n\nThao tác này sẽ dọn sạch văn bản trong PostgreSQL và toàn bộ Vector Point trên Qdrant Cloud.`;
  if (!confirm(confirmMsg)) return;

  const row = btnEl ? btnEl.closest("tr") : null;
  const originalHtml = btnEl ? btnEl.innerHTML : "";
  if (row) {
    row.classList.add("row-deleting");
  }
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.innerHTML = `<span class="spinner-inline"></span>`;
  }

  try {
    const res = await authFetch(`${API_BASE}/documents/${docId}`, {
      method: "DELETE"
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Lỗi khi xóa tài liệu");
    }

    showToast("Đã xóa tài liệu và các Vector liên quan thành công!", "success");

    // Zero-perceived-latency: instantly animate row away from DOM
    if (row) {
      row.style.transition = "all 0.25s ease";
      row.style.opacity = "0";
      row.style.transform = "translateX(24px)";
      setTimeout(() => {
        row.remove();
        allDocuments = allDocuments.filter(d => d.id !== docId);
        selectedDocIds.delete(docId);
        syncSelectAllState();
        updateBulkActionBar();
        renderDocumentsTable(allDocuments);
      }, 250);
    }

    loadStats();
    loadDocuments({ silent: true, force: true });
  } catch (err) {
    showToast(`Lỗi: ${err.message}`, "error");
    if (row) {
      row.classList.remove("row-deleting");
    }
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.innerHTML = originalHtml;
    }
  }
}

/* ============================================================
   BULK SELECTION & BATCH DELETE
   ============================================================ */

function initBulkActions() {
  const selectAll = document.getElementById("selectAllDocs");
  const btnCancel = document.getElementById("btnBulkCancel");
  const btnDelete = document.getElementById("btnBulkDelete");

  if (selectAll) {
    selectAll.addEventListener("change", () => {
      const checkboxes = document.querySelectorAll(".doc-row-checkbox");
      checkboxes.forEach(cb => {
        cb.checked = selectAll.checked;
        const tr = cb.closest("tr");
        if (selectAll.checked) {
          selectedDocIds.add(cb.value);
          if (tr) tr.classList.add("row-selected");
        } else {
          selectedDocIds.delete(cb.value);
          if (tr) tr.classList.remove("row-selected");
        }
      });
      updateBulkActionBar();
    });
  }

  if (btnCancel) {
    btnCancel.addEventListener("click", () => {
      selectedDocIds.clear();
      document.querySelectorAll(".doc-row-checkbox").forEach(cb => {
        cb.checked = false;
        cb.closest("tr")?.classList.remove("row-selected");
      });
      if (selectAll) {
        selectAll.checked = false;
        selectAll.indeterminate = false;
      }
      updateBulkActionBar();
    });
  }

  if (btnDelete) {
    btnDelete.addEventListener("click", deleteSelectedDocuments);
  }
}

function syncSelectAllState() {
  const selectAll = document.getElementById("selectAllDocs");
  if (!selectAll) return;
  const checkboxes = Array.from(document.querySelectorAll(".doc-row-checkbox"));
  if (checkboxes.length === 0) {
    selectAll.checked = false;
    selectAll.indeterminate = false;
    return;
  }
  const checkedCount = checkboxes.filter(cb => cb.checked).length;
  if (checkedCount === 0) {
    selectAll.checked = false;
    selectAll.indeterminate = false;
  } else if (checkedCount === checkboxes.length) {
    selectAll.checked = true;
    selectAll.indeterminate = false;
  } else {
    selectAll.checked = false;
    selectAll.indeterminate = true;
  }
}

function updateBulkActionBar() {
  const bar = document.getElementById("bulkActionBar");
  const countEl = document.getElementById("bulkSelectedCount");
  const deleteBtnText = document.getElementById("btnBulkDeleteText");
  const count = selectedDocIds.size;

  if (!bar) return;

  if (count > 0) {
    bar.style.display = "flex";
    if (countEl) countEl.textContent = `Đã chọn ${count} tài liệu`;
    if (deleteBtnText) deleteBtnText.textContent = `Xóa ${count} tài liệu đã chọn`;
  } else {
    bar.style.display = "none";
    const selectAll = document.getElementById("selectAllDocs");
    if (selectAll) {
      selectAll.checked = false;
      selectAll.indeterminate = false;
    }
  }
}

async function deleteSelectedDocuments() {
  if (selectedDocIds.size === 0) return;
  const count = selectedDocIds.size;
  const confirmMsg = `Bạn có chắc chắn muốn xóa vĩnh viễn ${count} tài liệu đã chọn?\n\nThao tác này sẽ dọn sạch văn bản trong PostgreSQL và toàn bộ Vector Point trên Qdrant Cloud.`;
  if (!confirm(confirmMsg)) return;

  const idsToDelete = Array.from(selectedDocIds);
  const btn = document.getElementById("btnBulkDelete");
  const btnCancel = document.getElementById("btnBulkCancel");
  const selectAll = document.getElementById("selectAllDocs");

  // Optimistic UI: làm mờ và khóa tương tác các dòng được chọn
  const checkedBoxes = Array.from(document.querySelectorAll(".doc-row-checkbox:checked"));
  checkedBoxes.forEach(cb => {
    const tr = cb.closest("tr");
    if (tr) tr.classList.add("row-deleting");
  });

  if (btn) {
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner-inline"></span> Đang xóa ${count} tài liệu...`;
  }
  if (btnCancel) btnCancel.disabled = true;
  if (selectAll) selectAll.disabled = true;

  try {
    const res = await authFetch(`${API_BASE}/documents/batch-delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ document_ids: idsToDelete }),
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Lỗi khi xóa hàng loạt tài liệu");
    }

    const data = await res.json();
    showToast(data.message || `Đã xóa thành công ${count} tài liệu!`, "success");

    // Animation trượt biến mất các dòng đã xóa
    checkedBoxes.forEach(cb => {
      const tr = cb.closest("tr");
      if (tr) {
        tr.style.transition = "all 0.25s ease";
        tr.style.opacity = "0";
        tr.style.transform = "translateX(24px)";
        setTimeout(() => tr.remove(), 250);
      }
    });

    selectedDocIds.clear();
    updateBulkActionBar();

    // Cập nhật thống kê và load ngầm bảng
    loadStats();
    await loadDocuments({ silent: true, force: true });
  } catch (err) {
    showToast(`Lỗi: ${err.message}`, "error");
    checkedBoxes.forEach(cb => {
      const tr = cb.closest("tr");
      if (tr) tr.classList.remove("row-deleting");
    });
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = `<span class="btn-bulk-icon">🗑</span> <span id="btnBulkDeleteText">Xóa các tài liệu đã chọn</span>`;
    }
    if (btnCancel) btnCancel.disabled = false;
    if (selectAll) selectAll.disabled = false;
  }
}

/* ============================================================
   INSPECT CHUNKS MODAL
   ============================================================ */

async function inspectDocument(docId) {
  const modal = document.getElementById("inspectModal");
  const modalBody = document.getElementById("inspectModalBody");
  const titleEl = document.getElementById("inspectDocTitle");
  const metaEl = document.getElementById("inspectDocMeta");
  const editBtn = document.getElementById("btnInspectEditDoc");

  currentInspectDoc = null;
  if (editBtn) {
    editBtn.hidden = true;
    editBtn.onclick = null;
  }

  modalBody.innerHTML = `
    <div style="text-align: center; padding: 40px; color: var(--text-muted);">
      <div class="spinner" style="border-top-color: var(--primary); margin-bottom: 8px;"></div>
      <div>Đang nạp chi tiết Chunks và Metadata từ Qdrant Cloud...</div>
    </div>
  `;
  openModal("inspectModal");

  try {
    const res = await authFetch(`${API_BASE}/documents/${docId}`);
    if (!res.ok) throw new Error("Không thể tải chi tiết tài liệu");
    const doc = await res.json();
    currentInspectDoc = doc;

    titleEl.textContent = doc.title;
    metaEl.textContent = `Chủ đề: ${doc.topic} • Trạng thái: ${doc.status} • Tổng số: ${doc.total_chunks} chunks • Cập nhật: ${doc.updated_at}`;

    if (editBtn) {
      editBtn.hidden = false;
      editBtn.onclick = () => {
        closeModal("inspectModal");
        openEditDocument(doc.id);
      };
    }

    const assets = Array.isArray(doc.assets) ? doc.assets : [];
    const assetsGalleryHtml = assets.length > 0 ? `
      <div class="doc-assets-section">
        <div class="doc-assets-heading">🖼️ Ảnh nguồn đính kèm (${assets.length})</div>
        <div class="doc-assets-grid">
          ${assets.map((asset, idx) => `
            <div class="doc-asset-card">
              <div class="doc-asset-thumb-wrap">
                <img class="doc-asset-img" data-asset-admin-url="${escapeHtml(asset.admin_url || asset.url || "")}" alt="${escapeHtml(asset.filename || `Ảnh ${idx + 1}`)}" />
              </div>
              <div class="doc-asset-meta">
                <span class="doc-asset-name" title="${escapeHtml(asset.filename || "")}">${escapeHtml(asset.filename || "image.webp")}</span>
                <span class="doc-asset-dims">${Number(asset.width || 0)}×${Number(asset.height || 0)}px • ${(Number(asset.size_bytes || 0) / 1024).toFixed(1)} KB</span>
              </div>
            </div>
          `).join("")}
        </div>
      </div>
    ` : "";

    if (!doc.chunks || doc.chunks.length === 0) {
      modalBody.innerHTML = `
        ${assetsGalleryHtml}
        <div style="text-align: center; padding: 30px; color: var(--text-muted);">
          Chưa có phân đoạn chunks nào cho tài liệu này.
        </div>
      `;
    } else {
      modalBody.innerHTML = `
        ${assetsGalleryHtml}
        <div class="chunk-view-toolbar" id="inspectChunkViewToolbar">
          <span class="chunk-view-label">Hiển thị nội dung chunk (${doc.chunks.length})</span>
          <div class="chunk-view-toggle" role="group" aria-label="Chế độ hiển thị phân đoạn">
            <button type="button" class="chunk-view-btn ${chunkDisplayMode === "markdown" ? "is-active" : ""}" data-chunk-mode="markdown">Markdown</button>
            <button type="button" class="chunk-view-btn ${chunkDisplayMode === "text" ? "is-active" : ""}" data-chunk-mode="text">Text thuần</button>
          </div>
        </div>
        <div class="chunks-list-container" id="inspectChunksList"></div>
      `;
      renderInspectChunks(doc);
      _bindChunkViewToggle(modalBody, (nextMode) => {
        chunkDisplayMode = nextMode;
        if (currentInspectDoc) renderInspectChunks(currentInspectDoc);
      });
    }

    if (assets.length > 0) {
      modalBody.querySelectorAll("img[data-asset-admin-url]").forEach(async (imgEl) => {
        const assetUrl = imgEl.getAttribute("data-asset-admin-url");
        if (!assetUrl) return;
        try {
          const assetRes = await authFetch(assetUrl);
          if (!assetRes.ok) return;
          const blob = await assetRes.blob();
          const objUrl = URL.createObjectURL(blob);
          imgEl.src = objUrl;
          imgEl.addEventListener("click", () => window.open(objUrl, "_blank", "noopener,noreferrer"));
        } catch (_) {
          // Ignore thumbnail preview errors
        }
      });
    }
  } catch (err) {
    modalBody.innerHTML = `
      <div style="text-align: center; padding: 30px; color: var(--danger);">
        ⚠️ Lỗi tải Chunks: ${err.message}
      </div>
    `;
  }
}

function renderInspectChunks(doc) {
  const container = document.getElementById("inspectChunksList");
  if (!container || !doc || !Array.isArray(doc.chunks)) return;
  container.innerHTML = doc.chunks.map(chk => {
    const cType = chk.content_type || "unknown";
    const typeClass = ["summary", "policy_rule", "faq", "table", "contact", "unknown"].includes(cType)
      ? cType : "unknown";
    const typeLabel = cType === "unknown" ? "Chưa xác định" : cType;
    const qdrantNote = chk.qdrant_status === "missing"
      ? "Point không có trong Qdrant; cần đồng bộ lại vector."
      : chk.qdrant_status === "unavailable"
        ? "Không đọc được Qdrant; metadata đang lấy từ dữ liệu đã lưu."
        : "";
    const keyTerms = chk.key_terms || [];

    return `
      <div class="chunk-card">
        <div class="chunk-top-meta">
          <div style="display: flex; align-items: center; gap: 8px;">
            <span class="chunk-index-badge">Chunk #${chk.chunk_index + 1} / ${chk.total_chunks || doc.total_chunks}</span>
            <span class="chunk-type-badge ${typeClass}">${escapeHtml(typeLabel)}</span>
          </div>
          <span style="font-size: 11px; color: var(--text-muted); font-family: monospace;">${escapeHtml(chk.chunk_id || "")}</span>
        </div>

        ${chk.breadcrumb ? `<div class="chunk-breadcrumb-text">📍 ${escapeHtml(chk.breadcrumb)}</div>` : ""}

        ${_renderChunkBodyHtml(chk.content || "", chunkDisplayMode, "chunk-body-pre", "chunk-markdown-body")}

        ${keyTerms.length > 0 ? `
          <div class="hit-tags" style="margin-top: 10px;">
            ${keyTerms.map(t => `<span class="tag-badge">🏷️ ${escapeHtml(t)}</span>`).join("")}
          </div>
        ` : ""}

        <div class="chunk-point-id">Point ID: ${escapeHtml(chk.qdrant_point_id || "")}</div>
        ${qdrantNote ? `<div class="chunk-qdrant-note" role="status">${qdrantNote}</div>` : ""}
      </div>
    `;
  }).join("");
}

/* ============================================================
   EDIT DOCUMENT & AUTO RE-EMBED
   ============================================================ */

async function openEditDocument(docId) {
  try {
    const res = await authFetch(`${API_BASE}/documents/${docId}`);
    if (!res.ok) throw new Error("Không thể tải thông tin tài liệu");
    const doc = await res.json();

    document.getElementById("editDocId").value = doc.id;
    document.getElementById("editTitle").value = doc.title || "";
    document.getElementById("editTopic").value = doc.topic || "";
    document.getElementById("editSubTopic").value = doc.sub_topic || "";
    document.getElementById("editStatus").value = doc.status || "active";
    syncCustomSelect(document.getElementById("editStatus"));
    document.getElementById("editApprover").value = doc.approver || "Rentzy Business Team";
    document.getElementById("editContent").value = doc.content || "";
    setEditContentMode("write");

    openModal("editModal");
  } catch (err) {
    showToast(`Lỗi: ${err.message}`, "error");
  }
}

async function saveEditDoc() {
  const docId = document.getElementById("editDocId").value;
  const btn = document.getElementById("btnSaveEditDoc");

  const title = document.getElementById("editTitle").value.trim();
  const topic = document.getElementById("editTopic").value.trim();
  const subTopic = document.getElementById("editSubTopic").value.trim();
  const status = document.getElementById("editStatus").value;
  const approver = document.getElementById("editApprover").value.trim();
  const content = document.getElementById("editContent").value.trim();

  if (!title || !content || !topic) {
    showToast("Vui lòng điền đủ Tiêu đề, Chủ đề và Nội dung", "error");
    return;
  }

  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> Đang Re-chunk & Đồng bộ Qdrant...`;

  try {
    const payload = {
      title: title,
      topic: topic,
      sub_topic: subTopic || null,
      status: status,
      approver: approver,
      content: content,
    };

    const res = await authFetch(`${API_BASE}/documents/${docId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!res.ok) {
      const errData = await res.json();
      throw new Error(errData.detail || "Lỗi khi cập nhật");
    }

    const data = await res.json();
    showToast(`Đã cập nhật và Re-embed thành công ${data.total_chunks} chunks lên Qdrant!`, "success");
    closeModal("editModal");

    loadStats();
    loadDocuments({ silent: true, force: true });
  } catch (err) {
    showToast(`Lỗi cập nhật: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.innerHTML = `<span>Lưu & Đồng Bộ Qdrant</span>`;
  }
}

/* ============================================================
   UPLOAD DOCX
   ============================================================ */

function initDropzone() {
  const dropzone = document.getElementById("dropzoneBox");
  const fileInput = document.getElementById("fileInput");
  const filesContainer = document.getElementById("filesChosenContainer");
  const filesList = document.getElementById("filesChosenList");
  const filesCountBadge = document.getElementById("filesCountBadge");
  const btnAddMore = document.getElementById("btnAddMoreFiles");
  const btnRemoveAll = document.getElementById("btnRemoveAllFiles");

  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });

  if (btnAddMore) {
    btnAddMore.addEventListener("click", () => fileInput.click());
  }

  if (btnRemoveAll) {
    btnRemoveAll.addEventListener("click", () => {
      selectedFiles = [];
      fileInput.value = "";
      renderSelectedFiles();
    });
  }

  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });

  dropzone.addEventListener("dragleave", () => {
    dropzone.classList.remove("dragover");
  });

  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    if (e.dataTransfer.files.length > 0) {
      handleFilesAdded(Array.from(e.dataTransfer.files));
    }
  });

  fileInput.addEventListener("change", (e) => {
    if (e.target.files.length > 0) {
      handleFilesAdded(Array.from(e.target.files));
    }
  });

  function isDocxFile(file) {
    return Boolean(file && file.name && file.name.toLowerCase().endsWith(".docx"));
  }

  function isSupportedImageFile(file) {
    if (!file) return false;
    const nameOk = /\.(png|jpe?g|webp)$/i.test(file.name || "");
    const typeOk = ["image/png", "image/jpeg", "image/webp"].includes((file.type || "").toLowerCase());
    return nameOk || typeOk;
  }

  function handleFilesAdded(files) {
    let rejectedCount = 0;

    files.forEach((file) => {
      if (!isDocxFile(file) && !isSupportedImageFile(file)) {
        rejectedCount++;
        return;
      }
      const exists = selectedFiles.some(f => f.name === file.name && f.size === file.size);
      if (!exists) {
        selectedFiles.push(file);
      }
    });

    if (rejectedCount > 0) {
      showToast(`Đã bỏ qua ${rejectedCount} file không phải .docx hoặc ảnh (.png, .jpg, .webp)`, "error");
    }

    renderSelectedFiles();
  }

  function renderSelectedFiles() {
    if (selectedFiles.length === 0) {
      if (filesContainer) filesContainer.style.display = "none";
      dropzone.style.display = "flex";
      return;
    }

    dropzone.style.display = "none";
    if (filesContainer) filesContainer.style.display = "flex";
    const imgCount = selectedFiles.filter(isSupportedImageFile).length;
    const docxCount = selectedFiles.length - imgCount;
    const countLabel = imgCount > 0 && docxCount > 0
      ? `Đã chọn ${selectedFiles.length} file (${docxCount} .docx, ${imgCount} ảnh)`
      : imgCount > 0
        ? `Đã chọn ${selectedFiles.length} ảnh`
        : `Đã chọn ${selectedFiles.length} file (.docx)`;
    if (filesCountBadge) filesCountBadge.textContent = countLabel;

    if (filesList) {
      filesList.innerHTML = selectedFiles.map((file, idx) => {
        const sizeKb = (file.size / 1024).toFixed(1);
        const isImg = isSupportedImageFile(file);
        const iconHtml = isImg
          ? `<span class="file-item-icon is-image">IMG</span>`
          : `<span class="file-item-icon">W</span>`;
        return `
          <div class="file-item-card" data-idx="${idx}" id="fileItemCard_${idx}">
            ${iconHtml}
            <div class="file-item-info">
              <span class="file-item-name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</span>
              <span class="file-item-size">${sizeKb} KB</span>
            </div>
            <span class="file-item-status-badge pending" id="fileStatusBadge_${idx}">Chờ nạp</span>
            <button type="button" class="file-item-remove" data-idx="${idx}" title="Bỏ file này" aria-label="Bỏ file ${escapeHtml(file.name)}">×</button>
          </div>
        `;
      }).join("");

      filesList.querySelectorAll(".file-item-remove").forEach(btn => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const removeIdx = parseInt(btn.getAttribute("data-idx"), 10);
          selectedFiles.splice(removeIdx, 1);
          fileInput.value = "";
          renderSelectedFiles();
        });
      });
    }
  }

  // Cho phép luồng upload dựng lại danh sách chỉ gồm các file cần thử lại.
  window.renderSelectedKnowledgeFiles = renderSelectedFiles;
}

function _extractErrorFromResponse(res, errData, fallbackPrefix) {
  const detail = errData && errData.detail;
  if (res.status === 429 && detail && detail.reason === "embedding_quota_exhausted") {
    const quotaError = new Error("Gemini embedding đã hết quota tạm thời.");
    quotaError.code = "embedding_quota_exhausted";
    quotaError.detail = detail;
    return quotaError;
  }
  const message = typeof detail === "string"
    ? detail
    : (detail && detail.message) || `${fallbackPrefix} HTTP ${res.status}`;
  return new Error(message);
}

function _renderPreviewChunksList(chunksListEl, previewChunks, mode = chunkDisplayMode) {
  if (!chunksListEl) return;
  currentPreviewChunks = Array.isArray(previewChunks) ? previewChunks : [];
  if (currentPreviewChunks.length === 0) {
    chunksListEl.innerHTML = `<div class="chunk-preview-item"><div class="chunk-preview-item-body">Chưa có chunk nào được tạo.</div></div>`;
    return;
  }
  chunksListEl.innerHTML = currentPreviewChunks.map((chunk) => {
    const terms = Array.isArray(chunk.key_terms) && chunk.key_terms.length > 0
      ? ` • Từ khóa: ${escapeHtml(chunk.key_terms.join(", "))}`
      : "";
    return `
      <div class="chunk-preview-item">
        <div class="chunk-preview-item-head">
          <span>#${Number(chunk.chunk_index) + 1} • ${escapeHtml(chunk.content_type || "policy_rule")} • ${escapeHtml(chunk.breadcrumb || chunk.section_title || "Mục chính")}${terms}</span>
          <span>${Number(chunk.char_count || 0)} ký tự</span>
        </div>
        ${_renderChunkBodyHtml(chunk.clean_content || "", mode, "chunk-preview-item-body", "chunk-preview-item-body chunk-markdown-body")}
      </div>
    `;
  }).join("");
}

function openImagePreviewDialog({ file, previewData, fileIndex, totalFiles }) {
  return new Promise((resolve) => {
    const modal = document.getElementById("imagePreviewModal");
    const thumb = document.getElementById("imgPreviewThumb");
    const queueBadge = document.getElementById("imgPreviewQueueBadge");
    const layoutBadge = document.getElementById("imgPreviewLayoutBadge");
    const chunkCountBadge = document.getElementById("imgPreviewChunkCountBadge");
    const tabChunkNum = document.getElementById("imgPreviewTabChunkNum");
    const filenameEl = document.getElementById("imgPreviewFilename");
    const warningsBox = document.getElementById("imgPreviewWarnings");
    const titleInput = document.getElementById("imgPreviewTitle");
    const topicInput = document.getElementById("imgPreviewTopic");
    const subTopicInput = document.getElementById("imgPreviewSubTopic");
    const versionInput = document.getElementById("imgPreviewVersion");
    const updatedAtInput = document.getElementById("imgPreviewUpdatedAt");
    const recordIdEl = document.getElementById("imgPreviewRecordId");
    const markdownInput = document.getElementById("imgPreviewMarkdown");
    const keywordsInput = document.getElementById("imgPreviewRetrievalKeywords");
    const keepTextCheck = document.getElementById("imgPreviewKeepText");
    const keepImageCheck = document.getElementById("imgPreviewKeepImage");
    const modeNoteEl = document.getElementById("imgPreviewModeNote");
    const tabsBarEl = document.getElementById("imgPreviewTabsBar");
    const chunksListEl = document.getElementById("imgPreviewChunksList");
    const markdownPanel = document.getElementById("imgPreviewMarkdownPanel");
    const keywordsPanel = document.getElementById("imgPreviewKeywordsPanel");
    const chunksPanel = document.getElementById("imgPreviewChunksPanel");
    const tabButtons = modal ? Array.from(modal.querySelectorAll(".preview-tab-btn")) : [];
    const btnClose = document.getElementById("btnCloseImagePreviewModal");
    const btnSkip = document.getElementById("btnSkipImagePreview");
    const btnConfirm = document.getElementById("btnConfirmImagePreview");

    if (!modal || !previewData || !previewData.document) {
      resolve({ action: "skip" });
      return;
    }

    const doc = previewData.document;
    const meta = doc.metadata || {};
    const objectUrl = URL.createObjectURL(file);

    if (thumb) thumb.src = objectUrl;
    if (queueBadge) queueBadge.textContent = `IMAGE PREVIEW • ${fileIndex + 1}/${totalFiles}`;
    if (layoutBadge) layoutBadge.textContent = `Bố cục: ${previewData.layout_type || "general"}`;
    const totalChunks = previewData.total_chunks || (previewData.preview_chunks || []).length;
    if (chunkCountBadge) chunkCountBadge.textContent = `${totalChunks} chunks dự kiến`;
    if (tabChunkNum) tabChunkNum.textContent = String(totalChunks);
    if (filenameEl) filenameEl.textContent = file.name || previewData.filename || "";

    if (warningsBox) {
      const warnings = Array.isArray(previewData.warnings) ? previewData.warnings.filter(Boolean) : [];
      if (warnings.length > 0) {
        warningsBox.hidden = false;
        warningsBox.innerHTML = `<strong>Lưu ý đọc ảnh:</strong><br>${warnings.map(w => `• ${escapeHtml(w)}`).join("<br>")}`;
      } else {
        warningsBox.hidden = true;
        warningsBox.innerHTML = "";
      }
    }

    if (titleInput) titleInput.value = doc.title || "";
    if (topicInput) topicInput.value = meta.topic || "Chính sách";
    if (subTopicInput) subTopicInput.value = meta.sub_topic || "";
    if (versionInput) versionInput.value = meta.version || "1.0";
    if (updatedAtInput) updatedAtInput.value = meta.updated_at || "";
    if (recordIdEl) recordIdEl.textContent = meta.record_id ? `ID: ${meta.record_id}` : "";
    if (markdownInput) markdownInput.value = doc.content || "";
    if (keywordsInput) {
      const keywordSeed = [doc.title, meta.topic, meta.sub_topic].filter(Boolean).join(" — ");
      keywordsInput.value = keywordSeed;
    }
    if (keepTextCheck) keepTextCheck.checked = true;
    if (keepImageCheck) keepImageCheck.checked = true;
    _renderPreviewChunksList(chunksListEl, previewData.preview_chunks || [], chunkDisplayMode);
    const previewChunkToolbar = document.getElementById("imgPreviewChunkViewToolbar");
    _bindChunkViewToggle(previewChunkToolbar, (nextMode) => {
      chunkDisplayMode = nextMode;
      _renderPreviewChunksList(chunksListEl, currentPreviewChunks, chunkDisplayMode);
    });

    let activeTab = "markdown";
    const syncPreviewMode = () => {
      const keepText = keepTextCheck ? Boolean(keepTextCheck.checked) : true;
      const keepImage = keepImageCheck ? Boolean(keepImageCheck.checked) : true;
      if (tabsBarEl) tabsBarEl.hidden = !keepText;
      if (keywordsPanel) keywordsPanel.hidden = keepText;
      if (markdownPanel) markdownPanel.hidden = !keepText || activeTab !== "markdown";
      if (chunksPanel) chunksPanel.hidden = !keepText || activeTab !== "chunks";
      if (btnConfirm) btnConfirm.disabled = !keepText && !keepImage;
      if (modeNoteEl) {
        modeNoteEl.classList.toggle("is-error", !keepText && !keepImage);
        if (!keepText && !keepImage) {
          modeNoteEl.textContent = "Cần giữ ít nhất Nội dung chữ hoặc Ảnh gốc để lưu vào Knowledge Base.";
        } else if (keepText && keepImage) {
          modeNoteEl.textContent = "Lưu đủ nội dung chữ (chunks) và giữ ảnh gốc để gửi kèm cho khách hàng.";
        } else if (keepText && !keepImage) {
          modeNoteEl.textContent = "Bỏ ảnh: chỉ nạp nội dung chữ (chunks) vào RAG; không lưu hay gửi ảnh cho khách.";
        } else {
          modeNoteEl.textContent = "Bỏ text: chỉ lưu ảnh gốc kèm 1 chunk từ khóa ngắn bên dưới để tìm đúng ảnh khi khách hỏi.";
        }
      }
    };

    const switchTab = (tabName) => {
      activeTab = tabName;
      tabButtons.forEach((tb) => tb.classList.toggle("is-active", tb.getAttribute("data-preview-tab") === tabName));
      syncPreviewMode();
    };
    switchTab("markdown");

    const tabListeners = [];
    tabButtons.forEach((tb) => {
      const handler = () => switchTab(tb.getAttribute("data-preview-tab") || "markdown");
      tb.addEventListener("click", handler);
      tabListeners.push([tb, handler]);
    });
    if (keepTextCheck) keepTextCheck.addEventListener("change", syncPreviewMode);
    if (keepImageCheck) keepImageCheck.addEventListener("change", syncPreviewMode);

    const cleanupAndResolve = (outcome) => {
      tabListeners.forEach(([el, fn]) => el.removeEventListener("click", fn));
      if (keepTextCheck) keepTextCheck.removeEventListener("change", syncPreviewMode);
      if (keepImageCheck) keepImageCheck.removeEventListener("change", syncPreviewMode);
      if (btnClose) btnClose.removeEventListener("click", onSkip);
      if (btnSkip) btnSkip.removeEventListener("click", onSkip);
      if (btnConfirm) btnConfirm.removeEventListener("click", onConfirm);
      URL.revokeObjectURL(objectUrl);
      closeModal("imagePreviewModal");
      resolve(outcome);
    };

    const onSkip = () => cleanupAndResolve({ action: "skip" });
    const onConfirm = () => {
      const keepText = keepTextCheck ? Boolean(keepTextCheck.checked) : true;
      const keepImage = keepImageCheck ? Boolean(keepImageCheck.checked) : true;
      if (!keepText && !keepImage) {
        showToast("Cần giữ ít nhất Nội dung chữ hoặc Ảnh gốc", "error");
        return;
      }
      const nextTitle = (titleInput?.value || "").trim();
      const nextTopic = (topicInput?.value || "").trim();
      const nextContent = keepText
        ? (markdownInput?.value || "").trim()
        : (keywordsInput?.value || "").trim();
      if (!nextTitle || !nextTopic || !nextContent) {
        showToast(
          keepText
            ? "Tiêu đề, chủ đề và nội dung Markdown không được để trống"
            : "Tiêu đề, chủ đề và từ khóa tìm ảnh không được để trống",
          "error"
        );
        return;
      }
      const baseContentType = meta.content_type && meta.content_type !== "image_asset"
        ? meta.content_type
        : "policy_rule";
      const updatedDoc = {
        title: nextTitle,
        content: nextContent,
        metadata: {
          ...meta,
          document_title: nextTitle,
          topic: nextTopic,
          sub_topic: (subTopicInput?.value || "").trim() || null,
          version: (versionInput?.value || "").trim() || meta.version || "1.0",
          updated_at: (updatedAtInput?.value || "").trim() || meta.updated_at,
          effective_date: (updatedAtInput?.value || "").trim() || meta.effective_date || meta.updated_at,
          content_type: keepText ? baseContentType : "image_asset",
          breadcrumb: `[${nextTitle}]`,
        },
      };
      cleanupAndResolve({ action: "confirm", document: updatedDoc, includeImage: keepImage });
    };

    if (btnClose) btnClose.addEventListener("click", onSkip);
    if (btnSkip) btnSkip.addEventListener("click", onSkip);
    if (btnConfirm) btnConfirm.addEventListener("click", onConfirm);
    openModal("imagePreviewModal");
  });
}

function initUploadForm() {
  const form = document.getElementById("uploadDocxForm");
  const btn = document.getElementById("btnUploadSubmit");
  const topicSelect = document.getElementById("topicInput");
  const customTopicInput = document.getElementById("customTopicInput");
  const imageHintsInput = document.getElementById("imageHintsInput");
  const imagePreviewToggle = document.getElementById("imagePreviewToggle");
  const progressContainer = document.getElementById("uploadProgressContainer");
  const progressStatus = document.getElementById("progressStatusText");
  const progressPercent = document.getElementById("progressPercentText");
  const progressBarFill = document.getElementById("progressBarFill");

  if (topicSelect && customTopicInput) {
    topicSelect.addEventListener("change", () => {
      if (topicSelect.value === "__custom__") {
        customTopicInput.classList.add("is-visible");
        customTopicInput.focus();
      } else {
        customTopicInput.classList.remove("is-visible");
        customTopicInput.value = "";
      }
    });
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!selectedFiles || selectedFiles.length === 0) {
      showToast("Vui lòng chọn ít nhất 1 file .docx hoặc ảnh chính sách trước khi nạp", "error");
      return;
    }

    let topic = topicSelect ? topicSelect.value : "";
    if (topic === "__custom__") {
      topic = (customTopicInput.value || "").trim();
      if (!topic) {
        showToast("Vui lòng nhập tên chủ đề hoặc chọn tự động nhận diện", "error");
        customTopicInput.focus();
        return;
      }
    }
    const approver = document.getElementById("approverInput").value;
    const hints = imageHintsInput ? (imageHintsInput.value || "").trim() : "";
    const previewEnabled = imagePreviewToggle ? Boolean(imagePreviewToggle.checked) : true;

    btn.disabled = true;
    btn.innerHTML = `<span class="spinner-inline"></span> Đang xử lý dữ liệu...`;

    // Ẩn nút xóa của từng file trong lúc đang nạp
    const removeBtns = form.querySelectorAll(".file-item-remove");
    removeBtns.forEach(b => { b.style.display = "none"; });

    if (progressContainer) {
      progressContainer.style.display = "flex";
      progressBarFill.style.width = "0%";
      progressPercent.textContent = "0%";
      progressStatus.textContent = `Chuẩn bị nạp ${selectedFiles.length} file...`;
    }

    const uploadFiles = [...selectedFiles];
    const total = uploadFiles.length;
    let successCount = 0;
    let failCount = 0;
    let skipCount = 0;
    let totalChunksIngested = 0;
    let completedCount = 0;
    let quotaPause = null;
    const retryFiles = [];

    for (let i = 0; i < total; i++) {
      const file = uploadFiles[i];
      const isImg = /\.(png|jpe?g|webp)$/i.test(file.name || "") || ["image/png", "image/jpeg", "image/webp"].includes((file.type || "").toLowerCase());
      const card = document.getElementById(`fileItemCard_${i}`);
      const badge = document.getElementById(`fileStatusBadge_${i}`);

      // Cập nhật card và badge trạng thái đang nạp
      if (card) {
        card.classList.remove("is-success", "is-error");
        card.classList.add("is-uploading");
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      if (badge) {
        badge.className = "file-item-status-badge uploading";
        badge.innerHTML = isImg && previewEnabled
          ? `<span class="spinner-inline"></span> Đang đọc ảnh...`
          : `<span class="spinner-inline"></span> Đang nạp...`;
      }

      // Cập nhật thanh tiến trình tổng thể
      const currentPercent = Math.round((i / total) * 100);
      if (progressBarFill) progressBarFill.style.width = `${currentPercent}%`;
      if (progressPercent) progressPercent.textContent = `${currentPercent}%`;
      if (progressStatus) progressStatus.textContent = `Đang xử lý file ${i + 1}/${total}: ${file.name}...`;

      try {
        const formData = new FormData();
        formData.append("file", file);
        if (topic) formData.append("topic", topic);
        if (approver) formData.append("approver", approver);
        if (isImg && hints) formData.append("hints", hints);

        let data;
        if (isImg && previewEnabled) {
          const extractRes = await authFetch(`${API_BASE}/extract-image`, {
            method: "POST",
            body: formData,
          });
          if (!extractRes.ok) {
            const errData = await extractRes.json().catch(() => ({}));
            throw _extractErrorFromResponse(extractRes, errData, "Lỗi đọc ảnh");
          }
          const previewData = await extractRes.json();
          const decision = await openImagePreviewDialog({
            file,
            previewData,
            fileIndex: i,
            totalFiles: total,
          });
          if (decision.action !== "confirm") {
            skipCount++;
            retryFiles.push(file);
            completedCount++;
            if (card) card.classList.remove("is-uploading");
            if (badge) {
              badge.className = "file-item-status-badge pending";
              badge.textContent = "Đã bỏ qua";
            }
            const nextPct = Math.round((completedCount / total) * 100);
            if (progressBarFill) progressBarFill.style.width = `${nextPct}%`;
            if (progressPercent) progressPercent.textContent = `${nextPct}%`;
            continue;
          }

          if (badge) {
            badge.className = "file-item-status-badge uploading";
            badge.innerHTML = `<span class="spinner-inline"></span> Đang đồng bộ...`;
          }
          const ingestForm = new FormData();
          ingestForm.append("document_json", JSON.stringify(decision.document));
          if (decision.includeImage !== false) {
            ingestForm.append("files", file);
          }
          const ingestRes = await authFetch(`${API_BASE}/ingest-with-assets`, {
            method: "POST",
            body: ingestForm,
          });
          if (!ingestRes.ok) {
            const errData = await ingestRes.json().catch(() => ({}));
            throw _extractErrorFromResponse(ingestRes, errData, "Lỗi đồng bộ");
          }
          const ingestData = await ingestRes.json();
          data = { total_chunks: (ingestData.total_chunks ?? previewData.total_chunks ?? 0) };
        } else {
          const endpoint = isImg ? `${API_BASE}/upload-image` : `${API_BASE}/upload-docx`;
          const res = await authFetch(endpoint, {
            method: "POST",
            body: formData,
          });

          if (!res.ok) {
            const errData = await res.json().catch(() => ({}));
            throw _extractErrorFromResponse(res, errData, "Lỗi");
          }

          data = await res.json();
        }
        successCount++;
        totalChunksIngested += (data.total_chunks || 0);

        if (card) {
          card.classList.remove("is-uploading");
          card.classList.add("is-success");
        }
        if (badge) {
          badge.className = "file-item-status-badge success";
          badge.textContent = `✓ ${data.total_chunks || 0} chunks`;
        }
        completedCount++;
      } catch (err) {
        if (err.code === "embedding_quota_exhausted") {
          quotaPause = err.detail || {};
          retryFiles.push(...uploadFiles.slice(i));

          if (card) {
            card.classList.remove("is-uploading", "is-error");
          }
          if (badge) {
            badge.className = "file-item-status-badge pending";
            badge.textContent = "Tạm dừng do hết quota";
          }
          for (let pendingIdx = i + 1; pendingIdx < total; pendingIdx++) {
            const pendingBadge = document.getElementById(`fileStatusBadge_${pendingIdx}`);
            if (pendingBadge) {
              pendingBadge.className = "file-item-status-badge pending";
              pendingBadge.textContent = "Chờ thử lại";
            }
          }
          break;
        }

        failCount++;
        retryFiles.push(file);
        completedCount++;
        if (card) {
          card.classList.remove("is-uploading");
          card.classList.add("is-error");
        }
        if (badge) {
          badge.className = "file-item-status-badge error";
          badge.textContent = `❌ Thất bại`;
          badge.title = err.message;
        }
      }

      // Cập nhật tiến trình sau khi xong file hiện tại
      const nextPercent = Math.round((completedCount / total) * 100);
      if (progressBarFill) progressBarFill.style.width = `${nextPercent}%`;
      if (progressPercent) progressPercent.textContent = `${nextPercent}%`;
    }

    // Kết thúc quá trình nạp
    if (progressStatus) {
      if (quotaPause) {
        const resumeText = quotaPause.resume_after
          ? ` Có thể thử lại sau ${new Date(quotaPause.resume_after).toLocaleString("vi-VN")}.`
          : " Hãy đổi API key hoặc thử lại khi quota được làm mới.";
        progressStatus.textContent = `Đã tạm dừng sau ${completedCount}/${total} file; còn ${retryFiles.length} file đang chờ.${resumeText}`;
      } else if (failCount === 0 && skipCount === 0) {
        progressStatus.textContent = `Hoàn tất! Đã nạp thành công toàn bộ ${successCount} file (${totalChunksIngested} chunks).`;
      } else if (failCount === 0 && skipCount > 0) {
        progressStatus.textContent = `Đã nạp ${successCount}/${total} file (${skipCount} ảnh được bỏ qua để xem lại).`;
      } else {
        progressStatus.textContent = `Đã nạp ${successCount}/${total} file. Có ${failCount} file gặp lỗi.`;
      }
    }

    if (quotaPause) {
      showToast(`Đã tạm dừng do hết quota embedding. ${retryFiles.length} file được giữ lại để thử lại.`, "warning");
    } else if (failCount === 0 && skipCount === 0) {
      showToast(`Nạp thành công toàn bộ ${successCount} file (${totalChunksIngested} chunks)!`, "success");
    } else if (failCount === 0 && skipCount > 0) {
      showToast(`Đã nạp ${successCount} file và giữ lại ${skipCount} ảnh đã bỏ qua.`, "warning");
    } else if (successCount > 0) {
      showToast(`Đã nạp ${successCount}/${total} file. Có ${failCount} file bị lỗi.`, "warning");
    } else {
      showToast(`Không thể nạp các file đã chọn. Vui lòng kiểm tra lại.`, "error");
    }

    // Cập nhật bảng và thống kê trong nền
    loadStats();
    loadDocuments({ silent: true, force: true });

    // Nếu toàn bộ thành công, tự động dọn form sau 3 giây
    if (!quotaPause && failCount === 0 && skipCount === 0) {
      setTimeout(() => {
        selectedFiles = [];
        document.getElementById("fileInput").value = "";
        const filesContainer = document.getElementById("filesChosenContainer");
        if (filesContainer) filesContainer.style.display = "none";
        document.getElementById("dropzoneBox").style.display = "flex";
        if (progressContainer) progressContainer.style.display = "none";

        if (topicSelect) {
          topicSelect.value = "";
          syncCustomSelect(topicSelect);
        }
        if (customTopicInput) {
          customTopicInput.classList.remove("is-visible");
          customTopicInput.value = "";
        }
        if (imageHintsInput) {
          imageHintsInput.value = "";
        }
      }, 3000);
    } else {
      // Chỉ giữ file lỗi thật sự hoặc chưa xử lý để lần thử sau không nạp lại file thành công.
      selectedFiles = retryFiles;
      if (typeof window.renderSelectedKnowledgeFiles === "function") {
        window.renderSelectedKnowledgeFiles();
      }
    }

    btn.disabled = false;
    btn.innerHTML = `<span aria-hidden="true">↑</span> Nạp vào Knowledge Base`;
  });
}

/* ============================================================
   LIVE RAG SEARCH TEST
   ============================================================ */

function initLiveSearch() {
  const queryInput = document.getElementById("searchQueryInput");
  const btn = document.getElementById("btnRunSearch");

  btn.addEventListener("click", runLiveSearch);
  queryInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") runLiveSearch();
  });
}

async function runLiveSearch() {
  const input = document.getElementById("searchQueryInput");
  const area = document.getElementById("searchResultsArea");
  const query = input.value.trim();

  if (!query) {
    showToast("Vui lòng nhập câu hỏi để tìm kiếm", "error");
    return;
  }

  area.innerHTML = `
    <div style="text-align: center; padding: 40px; color: var(--text-muted);">
      <div class="spinner" style="border-top-color: var(--gold); margin-bottom: 8px;"></div>
      <div>Đang truy vấn Qdrant Cloud Vector Database...</div>
    </div>
  `;

  try {
    const res = await authFetch(`${API_BASE}/search`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: query,
        top_k: 4,
        filter: { status: "active" }
      }),
    });

    if (!res.ok) throw new Error("Lỗi khi tìm kiếm");
    const data = await res.json();

    if (!data.results || data.results.length === 0) {
      area.innerHTML = `
        <div style="text-align: center; color: var(--text-muted); padding: 30px;">
          Không tìm thấy đoạn kiến thức nào khớp với ngưỡng tương đồng.
        </div>
      `;
      return;
    }

    area.innerHTML = data.results.map((hit, idx) => {
      const scorePct = Math.round(hit.score * 100);
      const meta = hit.metadata || {};
      const keyTerms = meta.key_terms || [];

      return `
        <div class="search-hit-card">
          <div class="hit-header">
            <div class="hit-breadcrumb" title="${escapeHtml(meta.breadcrumb || meta.document_title || "")}">
              #${idx + 1} 📍 ${escapeHtml(meta.breadcrumb || meta.document_title || "Kho Tri Thức")}
            </div>
            <div class="hit-score">Score: ${scorePct}%</div>
          </div>

          <div class="hit-content">${escapeHtml(hit.content)}</div>

          <div class="hit-tags">
            <span class="tag-badge" style="background: var(--primary-light); color: var(--primary);">
              ${escapeHtml(meta.topic || "Chính sách")}
            </span>
            ${meta.content_type ? `<span class="tag-badge">${escapeHtml(meta.content_type)}</span>` : ""}
            ${keyTerms.slice(0, 3).map(k => `<span class="tag-badge">🏷️ ${escapeHtml(k)}</span>`).join("")}
          </div>
        </div>
      `;
    }).join("");
  } catch (err) {
    area.innerHTML = `
      <div style="text-align: center; color: var(--danger); padding: 20px;">
        ⚠️ Lỗi tìm kiếm: ${err.message}
      </div>
    `;
  }
}

/* ============================================================
   FILTERS & MODALS
   ============================================================ */

function initFilters() {
  const refreshBtn = document.getElementById("btnRefreshDocs");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      loadDocuments({ force: true });
    });
  }

  const topicFilter = document.getElementById("topicFilter");
  const statusFilter = document.getElementById("statusFilter");

  function updateFilterBadge(select) {
    if (!select) return;
    const wrap = select.closest(".filter-wrap");
    if (!wrap) return;
    if (select.value) {
      wrap.classList.add("has-value");
    } else {
      wrap.classList.remove("has-value");
    }
  }

  function applyDocumentFilters() {
    selectedDocIds.clear();
    updateBulkActionBar();
    if (documentsCacheReady) renderDocumentsTable(allDocuments);
  }

  if (topicFilter) {
    topicFilter.addEventListener("change", () => {
      updateFilterBadge(topicFilter);
      applyDocumentFilters();
    });
  }

  if (statusFilter) {
    statusFilter.addEventListener("change", () => {
      updateFilterBadge(statusFilter);
      applyDocumentFilters();
    });
  }

  const searchInput = document.getElementById("tableSearchInput");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      applyDocumentFilters();
    });
  }
}

function initModals() {
  document.getElementById("btnSaveEditDoc").addEventListener("click", saveEditDoc);

  document.querySelectorAll("#editContentModeTabs [data-edit-tab]").forEach((btn) => {
    btn.addEventListener("click", () => setEditContentMode(btn.getAttribute("data-edit-tab") || "write"));
  });

  // Close modals when clicking backdrop
  document.querySelectorAll(".modal-backdrop").forEach(backdrop => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        backdrop.classList.remove("active");
      }
    });
  });
}

function setEditContentMode(mode) {
  const resolved = mode === "preview" ? "preview" : "write";
  const textarea = document.getElementById("editContent");
  const preview = document.getElementById("editContentPreview");
  document.querySelectorAll("#editContentModeTabs [data-edit-tab]").forEach((btn) => {
    const active = btn.getAttribute("data-edit-tab") === resolved;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  if (textarea) textarea.hidden = resolved !== "write";
  if (preview) {
    if (resolved === "preview") {
      preview.innerHTML = renderChunkMarkdown(textarea ? textarea.value : "");
      preview.hidden = false;
    } else {
      preview.hidden = true;
    }
  }
}

function openModal(id) {
  const modal = document.getElementById(id);
  if (modal) modal.classList.add("active");
}

function closeModal(id) {
  const modal = document.getElementById(id);
  if (modal) modal.classList.remove("active");
}

/* ============================================================
   HELPERS & TOAST
   ============================================================ */

function showToast(message, type = "success") {
  const container = document.getElementById("toastContainer");
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;

  const icon = type === "success" ? "✅" : type === "error" ? "❌" : "ℹ️";
  toast.innerHTML = `<span>${icon}</span><span>${escapeHtml(message)}</span>`;

  container.appendChild(toast);

  setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(15px)";
    toast.style.transition = "all 0.3s ease";
    setTimeout(() => toast.remove(), 300);
  }, 3500);
}

function escapeHtml(text) {
  if (!text) return "";
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function _formatInlineChunkMarkdown(rawText) {
  const placeholders = [];
  const stash = (html) => {
    const token = `\x00MD${placeholders.length}\x00`;
    placeholders.push(html);
    return token;
  };
  let text = String(rawText || "");
  text = text.replace(/`([^`\n]+)`/g, (_, code) => stash(`<code>${escapeHtml(code)}</code>`));
  text = text.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s<>")]+)\)/gi, (_, label, url) => (
    stash(`<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`)
  ));
  let safe = escapeHtml(text);
  safe = safe.replace(/\*\*([^\n*]+(?:\*[^\n*]+)*?)\*\*/g, "<strong>$1</strong>");
  safe = safe.replace(/(^|[^\*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  return safe.replace(/\x00MD(\d+)\x00/g, (_, idx) => placeholders[Number(idx)] || "");
}

function _splitMarkdownTableRow(line) {
  const trimmed = String(line || "").trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((cell) => cell.trim());
}

function _isMarkdownTableSeparator(line) {
  const trimmed = String(line || "").trim();
  if (!trimmed.includes("-") || !trimmed.includes("|")) return false;
  return /^\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?$/.test(trimmed);
}

function renderChunkMarkdown(rawText) {
  const lines = String(rawText || "").replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const rawLine = lines[i];
    const trimmed = rawLine.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    if (trimmed.startsWith("```")) {
      const codeLines = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      out.push(`<pre class="md-code-block"><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
      continue;
    }

    const headingMatch = rawLine.match(/^\s*(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      out.push(`<h${level}>${_formatInlineChunkMarkdown(headingMatch[2].trim())}</h${level}>`);
      i++;
      continue;
    }

    if (/^\s*(?:[-*_]\s*){3,}$/.test(trimmed)) {
      out.push("<hr />");
      i++;
      continue;
    }

    if (trimmed.includes("|") && i + 1 < lines.length && _isMarkdownTableSeparator(lines[i + 1])) {
      const headers = _splitMarkdownTableRow(rawLine);
      i += 2;
      const bodyRows = [];
      while (i < lines.length) {
        const rowTrim = lines[i].trim();
        if (!rowTrim || !rowTrim.includes("|")) break;
        bodyRows.push(_splitMarkdownTableRow(lines[i]));
        i++;
      }
      const headHtml = `<tr>${headers.map((h) => `<th>${_formatInlineChunkMarkdown(h)}</th>`).join("")}</tr>`;
      const bodyHtml = bodyRows.map((cells) => {
        const normalized = headers.map((_, idx) => cells[idx] ?? "");
        return `<tr>${normalized.map((c) => `<td>${_formatInlineChunkMarkdown(c)}</td>`).join("")}</tr>`;
      }).join("");
      out.push(`<div class="md-table-wrap"><table class="md-table"><thead>${headHtml}</thead><tbody>${bodyHtml}</tbody></table></div>`);
      continue;
    }

    if (/^\s*>\s?/.test(rawLine)) {
      const quoteLines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quoteLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      out.push(`<blockquote>${quoteLines.map((q) => _formatInlineChunkMarkdown(q)).join("<br />")}</blockquote>`);
      continue;
    }

    if (/^\s*[-*•]\s+/.test(rawLine)) {
      const items = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        items.push(`<li>${_formatInlineChunkMarkdown(lines[i].replace(/^\s*[-*•]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\s*\d+[.)]\s+/.test(rawLine)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        items.push(`<li>${_formatInlineChunkMarkdown(lines[i].replace(/^\s*\d+[.)]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith("```") &&
      !/^\s*(#{1,4})\s+/.test(lines[i]) &&
      !/^\s*(?:[-*_]\s*){3,}$/.test(lines[i].trim()) &&
      !/^\s*>\s?/.test(lines[i]) &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i]) &&
      !(lines[i].trim().includes("|") && i + 1 < lines.length && _isMarkdownTableSeparator(lines[i + 1]))
    ) {
      paraLines.push(_formatInlineChunkMarkdown(lines[i].trim()));
      i++;
    }
    if (paraLines.length > 0) {
      out.push(`<p>${paraLines.join("<br />")}</p>`);
    }
  }

  return out.join("");
}

function _renderChunkBodyHtml(content, mode, preClass, mdClass) {
  if (mode === "text") {
    return `<pre class="${preClass}">${escapeHtml(content)}</pre>`;
  }
  return `<div class="${mdClass}">${renderChunkMarkdown(content)}</div>`;
}

function _bindChunkViewToggle(container, onChange) {
  if (!container) return;
  const buttons = Array.from(container.querySelectorAll(".chunk-view-btn[data-chunk-mode]"));
  const syncButtons = () => {
    buttons.forEach((btn) => {
      const isActive = btn.getAttribute("data-chunk-mode") === chunkDisplayMode;
      btn.classList.toggle("is-active", isActive);
    });
  };
  syncButtons();
  buttons.forEach((btn) => {
    btn.onclick = () => {
      const next = btn.getAttribute("data-chunk-mode") === "text" ? "text" : "markdown";
      if (next === chunkDisplayMode) return;
      chunkDisplayMode = next;
      syncButtons();
      if (typeof onChange === "function") onChange(next);
    };
  });
}

/* ============================================================
   CUSTOM FLOATING SELECT DROPDOWN COMPONENT
   Replaces OS native select popup with modern luxury floating card.
   ============================================================ */

function initCustomSelects() {
  document.querySelectorAll(".select-wrapper select, .filter-wrap select").forEach(setupCustomSelect);

  if (!window.__customSelectGlobalListenerAdded) {
    window.__customSelectGlobalListenerAdded = true;

    // Close open menus when clicking outside
    document.addEventListener("click", (e) => {
      if (!e.target.closest(".custom-select")) {
        closeAllCustomSelects();
      }
    });

    // Close on Escape key
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeAllCustomSelects();
      }
    });
  }
}

function closeAllCustomSelects() {
  document.querySelectorAll(".custom-select.is-open").forEach(cs => {
    cs.classList.remove("is-open");
    const tr = cs.querySelector(".custom-select-trigger");
    if (tr) tr.setAttribute("aria-expanded", "false");
  });
}

function setupCustomSelect(selectEl) {
  if (!selectEl) return;
  if (selectEl.__customSelect) {
    syncCustomSelect(selectEl);
    return;
  }

  const parent = selectEl.parentElement;
  if (!parent) return;

  // Mark parent so CSS hides the old static chevron ::after
  parent.classList.add("has-custom-select");

  // Visually hide native select while keeping it in DOM for values & events
  selectEl.classList.add("custom-select-native-hidden");

  // Create custom container
  const container = document.createElement("div");
  container.className = "custom-select";
  container.dataset.selectId = selectEl.id || "";

  // Trigger button
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "custom-select-trigger";
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");

  const labelSpan = document.createElement("span");
  labelSpan.className = "custom-select-label";

  const arrowSpan = document.createElement("span");
  arrowSpan.className = "custom-select-arrow";
  arrowSpan.setAttribute("aria-hidden", "true");
  arrowSpan.innerHTML = `<svg width="10" height="6" viewBox="0 0 10 6" fill="none"><path d="m1 1 4 4 4-4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

  trigger.appendChild(labelSpan);
  trigger.appendChild(arrowSpan);
  container.appendChild(trigger);

  // Floating menu
  const menu = document.createElement("div");
  menu.className = "custom-select-menu";
  menu.setAttribute("role", "listbox");
  menu.tabIndex = -1;
  container.appendChild(menu);

  // Insert right after select
  selectEl.insertAdjacentElement("afterend", container);

  selectEl.__customSelect = {
    container,
    trigger,
    labelSpan,
    arrowSpan,
    menu
  };

  // Toggle open/close on trigger click
  trigger.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();

    const isOpen = container.classList.contains("is-open");
    closeAllCustomSelects();

    if (!isOpen) {
      // Determine vertical positioning (drop-up if near bottom of viewport)
      const rect = trigger.getBoundingClientRect();
      const spaceBelow = window.innerHeight - rect.bottom;
      if (spaceBelow < 250 && rect.top > 250) {
        container.classList.add("drop-up");
      } else {
        container.classList.remove("drop-up");
      }

      container.classList.add("is-open");
      trigger.setAttribute("aria-expanded", "true");
    }
  });

  // Listen to native change event if triggered externally
  selectEl.addEventListener("change", () => {
    syncCustomSelect(selectEl);
  });

  syncCustomSelect(selectEl);
}

function syncCustomSelect(selectEl) {
  if (!selectEl) return;
  const cs = selectEl.__customSelect;
  if (!cs) {
    setupCustomSelect(selectEl);
    return;
  }

  const { container, trigger, labelSpan, menu } = cs;

  // Selected option text
  const selectedOpt = selectEl.options[selectEl.selectedIndex] || selectEl.options[0];
  labelSpan.textContent = selectedOpt ? selectedOpt.textContent : "";

  // Rebuild menu options
  menu.innerHTML = "";
  Array.from(selectEl.options).forEach(opt => {
    const isSelected = opt.value === selectEl.value;
    const optEl = document.createElement("div");
    optEl.className = "custom-select-option" + (isSelected ? " is-selected" : "");
    optEl.setAttribute("role", "option");
    optEl.setAttribute("aria-selected", isSelected ? "true" : "false");
    optEl.dataset.value = opt.value;

    const textSpan = document.createElement("span");
    textSpan.className = "opt-text";
    textSpan.textContent = opt.textContent;

    const checkSpan = document.createElement("span");
    checkSpan.className = "opt-check";
    checkSpan.textContent = "✓";

    optEl.appendChild(textSpan);
    optEl.appendChild(checkSpan);

    optEl.addEventListener("click", (e) => {
      e.stopPropagation();
      if (selectEl.value !== opt.value) {
        selectEl.value = opt.value;
        syncCustomSelect(selectEl);
        // Trigger native change event so all attached listeners fire (e.g. loadDocuments, badges)
        selectEl.dispatchEvent(new Event("change", { bubbles: true }));
      }
      closeAllCustomSelects();
    });

    menu.appendChild(optEl);
  });

  // Update filter badge state if in .filter-wrap
  const wrap = selectEl.closest(".filter-wrap");
  if (wrap) {
    if (selectEl.value) {
      wrap.classList.add("has-value");
    } else {
      wrap.classList.remove("has-value");
    }
  }
}
