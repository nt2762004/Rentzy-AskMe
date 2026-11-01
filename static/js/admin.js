/**
 * RENTZY KNOWLEDGE BASE ADMIN DASHBOARD CONTROLLER
 * Connects directly to FastAPI backend, PostgreSQL, and Qdrant Cloud.
 */

const API_BASE = "/api/v1/knowledge";

// State
let allDocuments = [];
let selectedFiles = [];
let selectedDocIds = new Set();

/* ============================================================
   ADMIN AUTHENTICATION & SECURE ACCESS CONTROLLER
   ============================================================ */

const AUTH_STORAGE_KEY = "rentzy_admin_token";

function getAdminToken() {
  try {
    return sessionStorage.getItem(AUTH_STORAGE_KEY) || localStorage.getItem(AUTH_STORAGE_KEY);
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

function showAdminAuthOverlay() {
  const overlay = document.getElementById("adminAuthOverlay");
  const logoutBtn = document.getElementById("btnAdminLogout");
  const pwdInput = document.getElementById("adminPasswordInput");
  const errorEl = document.getElementById("adminAuthError");
  if (overlay) overlay.classList.remove("auth-hidden");
  if (logoutBtn) logoutBtn.style.display = "none";
  if (errorEl) {
    errorEl.textContent = "";
    errorEl.style.display = "none";
  }
  if (pwdInput) {
    pwdInput.value = "";
    pwdInput.classList.remove("input-error");
    setTimeout(() => pwdInput.focus(), 150);
  }
}

function hideAdminAuthOverlay() {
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
    const res = await fetch("/api/v1/auth/admin-verify", {
      headers: { "Authorization": `Bearer ${token}` }
    });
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
    removeAdminToken();
    showAdminAuthOverlay();
    return false;
  }
}

async function handleAdminLogin() {
  const pwdInput = document.getElementById("adminPasswordInput");
  const submitBtn = document.getElementById("btnAdminLoginSubmit");
  const errorEl = document.getElementById("adminAuthError");
  const pwd = pwdInput ? pwdInput.value.trim() : "";

  function showError(msg) {
    if (errorEl) {
      errorEl.textContent = msg;
      errorEl.style.display = "block";
    }
    if (pwdInput) {
      pwdInput.classList.add("input-error");
      pwdInput.focus();
    }
  }

  if (!pwd) {
    showError("Vui lòng nhập mật khẩu quản trị.");
    return;
  }

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.innerHTML = "<span>Đang xác thực...</span>";
  }

  try {
    const res = await fetch("/api/v1/auth/admin-login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: pwd })
    });

    const data = await res.json();
    if (!res.ok || !data.success) {
      showError(data.detail || "Mật khẩu quản trị không chính xác!");
      return;
    }

    setAdminToken(data.token);
    hideAdminAuthOverlay();

    // Tải dữ liệu ban đầu
    loadStats();
    loadDocuments();
  } catch (err) {
    showError("Không thể kết nối đến máy chủ xác thực. Vui lòng thử lại!");
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.innerHTML = `
        <span>Xác nhận truy cập</span>
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <line x1="5" y1="12" x2="19" y2="12"></line>
          <polyline points="12 5 19 12 12 19"></polyline>
        </svg>
      `;
    }
  }
}

async function handleAdminLogout() {
  try {
    await fetch("/api/v1/auth/admin-logout", { method: "POST" });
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
    pwdInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        handleAdminLogin();
      }
    });
    pwdInput.addEventListener("input", () => {
      pwdInput.classList.remove("input-error");
      const errorEl = document.getElementById("adminAuthError");
      if (errorEl) {
        errorEl.textContent = "";
        errorEl.style.display = "none";
      }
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

function initBrandSyncListener() {
  const syncBtn = document.getElementById("btnSyncBrands");
  if (!syncBtn) return;

  syncBtn.addEventListener("click", async () => {
    if (syncBtn.disabled) return;
    const originalText = syncBtn.textContent;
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
      showToast(data.message || `Đã đồng bộ xong! Hiện có ${data.total_brands} thương hiệu.`, "success");
    } catch (err) {
      showToast("Lỗi đồng bộ thương hiệu: " + (err.message || err), "error");
    } finally {
      syncBtn.disabled = false;
      syncBtn.textContent = originalText;
    }
  });
}

// Initialize on DOM load
document.addEventListener("DOMContentLoaded", async () => {
  initAdminAuthListeners();
  initBrandSyncListener();
  initDropzone();
  initUploadForm();
  initLiveSearch();
  initFilters();
  initModals();
  initCustomSelects();
  initBulkActions();

  // Kiểm tra xác thực trước khi tải dữ liệu
  const isAuthed = await checkAdminAuth();
  if (isAuthed) {
    loadStats();
    loadDocuments();
  }
});

/* ============================================================
   STATS & METRICS
   ============================================================ */

async function loadStats() {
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

async function loadDocuments(silent = false) {
  const tbody = document.getElementById("documentsTableBody");
  if (!silent) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" style="text-align: center; padding: 40px; color: var(--text-muted);">
          <div class="spinner" style="border-top-color: var(--primary); margin-bottom: 8px;"></div>
          <div>Đang đồng bộ dữ liệu với máy chủ...</div>
        </td>
      </tr>
    `;
  }

  try {
    const topic = document.getElementById("topicFilter").value;
    const status = document.getElementById("statusFilter").value;

    const params = new URLSearchParams();
    if (topic) params.append("topic", topic);
    if (status) params.append("status", status);

    const res = await authFetch(`${API_BASE}/documents?${params.toString()}`);
    if (!res.ok) throw new Error("Lỗi khi tải danh sách tài liệu");

    allDocuments = await res.json();
    
    // Đồng bộ lại danh sách ID đang chọn, bỏ qua ID không còn tồn tại
    const currentIds = new Set(allDocuments.map(d => d.id));
    selectedDocIds.forEach(id => {
      if (!currentIds.has(id)) selectedDocIds.delete(id);
    });
    updateBulkActionBar();

    populateTopicFilterOptions(allDocuments);
    renderDocumentsTable(allDocuments);
  } catch (err) {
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

  const filtered = docs.filter(d => {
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
            <button class="action-btn btn-delete" onclick="deleteDocument('${d.id}', '${escapeHtml(d.title)}', this)" title="Xóa tài liệu và Vector trên Qdrant">
              🗑
            </button>
          </div>
        </td>
      </tr>
    `;
  }).join("");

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
    await loadDocuments(true);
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
        const countLabel = document.getElementById("documentCountLabel");
        if (countLabel) countLabel.textContent = `${allDocuments.length} tài liệu`;
      }, 250);
    }

    loadStats();
    loadDocuments(true);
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
    await loadDocuments(true);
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

    titleEl.textContent = doc.title;
    metaEl.textContent = `Chủ đề: ${doc.topic} • Trạng thái: ${doc.status} • Tổng số: ${doc.total_chunks} chunks • Cập nhật: ${doc.updated_at}`;

    if (!doc.chunks || doc.chunks.length === 0) {
      modalBody.innerHTML = `
        <div style="text-align: center; padding: 30px; color: var(--text-muted);">
          Chưa có phân đoạn chunks nào cho tài liệu này.
        </div>
      `;
      return;
    }

    modalBody.innerHTML = `
      <div class="chunks-list-container">
        ${doc.chunks.map(chk => {
          const cType = chk.content_type || "policy_rule";
          const keyTerms = chk.key_terms || [];

          return `
            <div class="chunk-card">
              <div class="chunk-top-meta">
                <div style="display: flex; align-items: center; gap: 8px;">
                  <span class="chunk-index-badge">Chunk #${chk.chunk_index + 1} / ${chk.total_chunks || doc.total_chunks}</span>
                  <span class="chunk-type-badge ${cType}">${cType}</span>
                </div>
                <span style="font-size: 11px; color: var(--text-muted); font-family: monospace;">${escapeHtml(chk.chunk_id || "")}</span>
              </div>

              ${chk.breadcrumb ? `<div class="chunk-breadcrumb-text">📍 ${escapeHtml(chk.breadcrumb)}</div>` : ""}

              <pre class="chunk-body-pre">${escapeHtml(chk.content)}</pre>

              ${keyTerms.length > 0 ? `
                <div class="hit-tags" style="margin-top: 10px;">
                  ${keyTerms.map(t => `<span class="tag-badge">🏷️ ${escapeHtml(t)}</span>`).join("")}
                </div>
              ` : ""}

              <div class="chunk-point-id">Point ID: ${escapeHtml(chk.qdrant_point_id || "")}</div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  } catch (err) {
    modalBody.innerHTML = `
      <div style="text-align: center; padding: 30px; color: var(--danger);">
        ⚠️ Lỗi tải Chunks: ${err.message}
      </div>
    `;
  }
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
    loadDocuments(true);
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

  function handleFilesAdded(files) {
    let rejectedCount = 0;

    files.forEach((file) => {
      if (!file.name.toLowerCase().endsWith(".docx")) {
        rejectedCount++;
        return;
      }
      const exists = selectedFiles.some(f => f.name === file.name && f.size === file.size);
      if (!exists) {
        selectedFiles.push(file);
      }
    });

    if (rejectedCount > 0) {
      showToast(`Đã bỏ qua ${rejectedCount} file không phải định dạng .docx`, "error");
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
    if (filesCountBadge) filesCountBadge.textContent = `Đã chọn ${selectedFiles.length} file (.docx)`;

    if (filesList) {
      filesList.innerHTML = selectedFiles.map((file, idx) => {
        const sizeKb = (file.size / 1024).toFixed(1);
        return `
          <div class="file-item-card" data-idx="${idx}" id="fileItemCard_${idx}">
            <span class="file-item-icon">W</span>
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
}

function initUploadForm() {
  const form = document.getElementById("uploadDocxForm");
  const btn = document.getElementById("btnUploadSubmit");
  const topicSelect = document.getElementById("topicInput");
  const customTopicInput = document.getElementById("customTopicInput");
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
      showToast("Vui lòng chọn ít nhất 1 file .docx trước khi nạp", "error");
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

    btn.disabled = true;
    btn.innerHTML = `<span class="spinner-inline"></span> Đang nạp dữ liệu...`;

    // Ẩn nút xóa của từng file trong lúc đang nạp
    const removeBtns = form.querySelectorAll(".file-item-remove");
    removeBtns.forEach(b => { b.style.display = "none"; });

    if (progressContainer) {
      progressContainer.style.display = "flex";
      progressBarFill.style.width = "0%";
      progressPercent.textContent = "0%";
      progressStatus.textContent = `Chuẩn bị nạp ${selectedFiles.length} file...`;
    }

    const total = selectedFiles.length;
    let successCount = 0;
    let failCount = 0;
    let totalChunksIngested = 0;

    for (let i = 0; i < total; i++) {
      const file = selectedFiles[i];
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
        badge.innerHTML = `<span class="spinner-inline"></span> Đang nạp...`;
      }

      // Cập nhật thanh tiến trình tổng thể
      const currentPercent = Math.round((i / total) * 100);
      if (progressBarFill) progressBarFill.style.width = `${currentPercent}%`;
      if (progressPercent) progressPercent.textContent = `${currentPercent}%`;
      if (progressStatus) progressStatus.textContent = `Đang nạp file ${i + 1}/${total}: ${file.name}...`;

      try {
        const formData = new FormData();
        formData.append("file", file);
        if (topic) formData.append("topic", topic);
        if (approver) formData.append("approver", approver);

        const res = await authFetch(`${API_BASE}/upload-docx`, {
          method: "POST",
          body: formData,
        });

        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || `Lỗi HTTP ${res.status}`);
        }

        const data = await res.json();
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
      } catch (err) {
        failCount++;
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
      const nextPercent = Math.round(((i + 1) / total) * 100);
      if (progressBarFill) progressBarFill.style.width = `${nextPercent}%`;
      if (progressPercent) progressPercent.textContent = `${nextPercent}%`;
    }

    // Kết thúc quá trình nạp
    if (progressStatus) {
      if (failCount === 0) {
        progressStatus.textContent = `Hoàn tất! Đã nạp thành công toàn bộ ${successCount} file (${totalChunksIngested} chunks).`;
      } else {
        progressStatus.textContent = `Đã nạp ${successCount}/${total} file. Có ${failCount} file gặp lỗi.`;
      }
    }

    if (failCount === 0) {
      showToast(`Nạp thành công toàn bộ ${successCount} file (${totalChunksIngested} chunks)!`, "success");
    } else if (successCount > 0) {
      showToast(`Đã nạp ${successCount}/${total} file. Có ${failCount} file bị lỗi.`, "warning");
    } else {
      showToast(`Không thể nạp các file đã chọn. Vui lòng kiểm tra lại.`, "error");
    }

    // Cập nhật bảng và thống kê trong nền
    loadStats();
    loadDocuments(true);

    // Nếu toàn bộ thành công, tự động dọn form sau 3 giây
    if (failCount === 0) {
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
      }, 3000);
    } else {
      // Cho phép người dùng xóa các file bị lỗi
      removeBtns.forEach(b => { b.style.display = "grid"; });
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
      loadStats();
      loadDocuments();
      showToast("Đã làm mới dữ liệu!", "info");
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

  if (topicFilter) {
    topicFilter.addEventListener("change", () => {
      updateFilterBadge(topicFilter);
      loadDocuments();
    });
  }

  if (statusFilter) {
    statusFilter.addEventListener("change", () => {
      updateFilterBadge(statusFilter);
      loadDocuments();
    });
  }

  const searchInput = document.getElementById("tableSearchInput");
  if (searchInput) {
    searchInput.addEventListener("input", () => {
      renderDocumentsTable(allDocuments);
    });
  }
}

function initModals() {
  document.getElementById("btnSaveEditDoc").addEventListener("click", saveEditDoc);

  // Close modals when clicking backdrop
  document.querySelectorAll(".modal-backdrop").forEach(backdrop => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) {
        backdrop.classList.remove("active");
      }
    });
  });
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
