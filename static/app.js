const state = {
  peerIp: "",
  localIp: "",
  tcpPort: 9009,
  localAppPort: 5000,
  localTcpPort: 9009,
  outbox: [],
  selected: new Set(),
  selectedInbox: new Set(),
  transferId: null,
  transferStartTime: null,
  transferTotalSize: 0,
  currentOperation: null,
  uploadXhr: null,
  monitoringTransferId: null,
  monitorInterval: null,
  receiveMonitorInterval: null,
  transferCompleted: false,
  receiveTransfers: [],
  lastProgressPercent: 0,
  cancelRequested: false,
  currentDownloadFolder: "inbox",
};

const byId = (id) => document.getElementById(id);

class Toast {
  static create(message, type = "info", duration = 3000) {
    const container = byId("toastContainer");
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;

    const trimmedMessage = message.trim();
    const leadingIcons = ["✅", "❌", "ℹ️", "⚠️", "📁", "📤", "📥", "📋"];
    const leadingIcon = leadingIcons.find((icon) =>
      trimmedMessage.startsWith(icon),
    );

    const normalizeIcon = (icon) => icon.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

    const normalizedMessage = leadingIcon
      ? trimmedMessage.replace(
          new RegExp("^(" + normalizeIcon(leadingIcon) + ")+\\s*"),
          leadingIcon + " ",
        )
      : trimmedMessage;

    // Deduplicate toasts: ignore duplicate pop-ups within 3 seconds or existing matching DOM toasts
    const existingToasts = Array.from(container.children);
    const isDuplicate = existingToasts.some((el) => {
      const msgEl = el.querySelector(".toast-message");
      return msgEl && msgEl.textContent.trim() === normalizedMessage.trim();
    });

    if (isDuplicate || (Toast._lastMsg === normalizedMessage && Date.now() - (Toast._lastTime || 0) < 3000)) {
      return;
    }
    Toast._lastMsg = normalizedMessage;
    Toast._lastTime = Date.now();

    const showIcon = !leadingIcon;
    let icon = "";
    if (showIcon) {
      icon = "💬";
      if (type === "success") icon = "✅";
      else if (type === "error") icon = "❌";
      else if (type === "info") icon = "ℹ️";
    }

    toast.innerHTML = `
      <span class="toast-icon">${icon}</span>
      <span class="toast-message">${normalizedMessage}</span>
    `;

    container.appendChild(toast);

    setTimeout(() => {
      if (toast.parentElement) {
        toast.classList.add("removing");
        setTimeout(() => toast.remove(), 400);
      }
    }, duration);
  }

  static success(message, duration) {
    Toast.create(message, "success", duration);
  }

  static error(message, duration) {
    Toast.create(message, "error", duration);
  }

  static info(message, duration) {
    Toast.create(message, "info", duration);
  }
}

function addButtonClickAnimation(btn) {
  btn.addEventListener("click", function (e) {
    const ripple = document.createElement("span");
    ripple.style.position = "absolute";
    ripple.style.pointerEvents = "none";
    this.style.position = "relative";
    this.style.overflow = "hidden";
  });
}

function fmtBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(2)} KB`;
  if (bytes < 1024 * 1024 * 1024)
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function triggerDownload(url) {
  const a = document.createElement('a');
  a.href = url;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

function saveInboxFileToDownloads(filename, fileId) {
  triggerDownload(`/download/${encodeURIComponent(filename)}`);
  setTimeout(async () => {
    try {
      const id = fileId || filename;
      await fetchJSON(`/api/inbox/${encodeURIComponent(id)}`, { method: "DELETE" });
      await refreshInbox();
    } catch (_) {}
  }, 1500);
}

function saveOutboxFileToDownloads(fileId) {
  triggerDownload(`/download-outbox/${encodeURIComponent(fileId)}`);
}

function normalizePercent(value) {
  const pct = Number(value);
  if (!Number.isFinite(pct)) return 0;
  return Math.min(Math.max(pct, 0), 100);
}

function setStatus(text) {
  // No-op to avoid duplicate toast notifications
}

function setButtonLoading(btn, isLoading) {
  if (isLoading) {
    btn.classList.add("loading");
    btn.disabled = true;
  } else {
    btn.classList.remove("loading");
    btn.disabled = false;
  }
}

// Remove spinner logic
function showTransferSpinner() {}
function hideTransferSpinner() {}

function showTransferProgress() {
  const progressContainer = document.querySelector(".progress");
  if (progressContainer) progressContainer.classList.remove("hidden");

  const bar = byId("bar");
  if (bar) bar.classList.add("bar-active");

  const pctText = byId("progressPercent");
  if (pctText) pctText.classList.remove("hidden");

  const movableCircle = byId("movableCircle");
  if (movableCircle) {
    movableCircle.classList.remove("hidden");
    movableCircle.style.animationPlayState = "running";
  }
}

function hideTransferProgress() {
  const progressContainer = document.querySelector(".progress");
  if (progressContainer) progressContainer.classList.add("hidden");

  const pctText = byId("progressPercent");
  if (pctText) pctText.classList.add("hidden");

  const movableCircle = byId("movableCircle");
  if (movableCircle) {
    movableCircle.classList.add("hidden");
    movableCircle.style.animationPlayState = "paused";
  }
}

function updateProgressDisplay(pct, speedBps, bytesDone, bytesTotal, etaText, filesCompletedText) {
  const normPct = Math.min(100, Math.max(0, Math.round(pct)));

  // Update speed gauge
  if (typeof updateSpeedGauge === "function") {
    updateSpeedGauge(speedBps);
  }

  // Update ETA
  const etaEl = byId("transferEta");
  if (etaEl) etaEl.textContent = etaText || "ETA: --";

  // Update Stats Cards
  const currentFileSizeEl = byId("currentFileSize");
  if (currentFileSizeEl) {
    currentFileSizeEl.textContent = `${fmtBytes(bytesDone)} / ${fmtBytes(bytesTotal)} (${normPct}%)`;
  }

  const totalFileSizeEl = byId("totalFileSize");
  if (totalFileSizeEl) {
    totalFileSizeEl.textContent = fmtBytes(bytesTotal);
  }

  const filesCompletedEl = byId("filesCompleted");
  if (filesCompletedEl && filesCompletedText) {
    filesCompletedEl.textContent = filesCompletedText;
  }
}

function markTransferCompleted(totalBytes, totalFiles, customMsg) {
  const transferBadge = byId("transferBadge");
  if (transferBadge) {
    transferBadge.textContent = "Idle";
    transferBadge.className = "status-badge status-idle";
    transferBadge.style.backgroundColor = "";
    transferBadge.style.color = "";
  }

  const cancelBtn = byId("cancelTransfer");
  if (cancelBtn) cancelBtn.disabled = true;

  const etaEl = byId("transferEta");
  if (etaEl) etaEl.textContent = "ETA: --";

  const speedBadge = byId("speedBadge");
  if (speedBadge) {
    speedBadge.classList.add("hidden");
  }

  const statusIndicator = document.querySelector(".status-indicator");
  if (statusIndicator) {
    statusIndicator.classList.remove("active");
    statusIndicator.classList.add("idle");
  }

  if (typeof hideTransferProgress === "function") {
    hideTransferProgress();
  }

  if (totalBytes > 0) {
    const currentFileSizeEl = byId("currentFileSize");
    if (currentFileSizeEl) {
      currentFileSizeEl.textContent = `${fmtBytes(totalBytes)} / ${fmtBytes(totalBytes)} (100%)`;
    }

    const totalFileSizeEl = byId("totalFileSize");
    if (totalFileSizeEl) {
      totalFileSizeEl.textContent = fmtBytes(totalBytes);
    }
  } else {
    const currentFileSizeEl = byId("currentFileSize");
    if (currentFileSizeEl) currentFileSizeEl.textContent = "0 B / 0 B (0%)";
    const totalFileSizeEl = byId("totalFileSize");
    if (totalFileSizeEl) totalFileSizeEl.textContent = "0 B";
  }

  if (totalFiles > 0) {
    const filesCompletedEl = byId("filesCompleted");
    if (filesCompletedEl) {
      filesCompletedEl.textContent = `${totalFiles} / ${totalFiles}`;
    }
  } else {
    const filesCompletedEl = byId("filesCompleted");
    if (filesCompletedEl) filesCompletedEl.textContent = "0 / 0";
  }
}

function updateMovableCircleColor(progress) {}
function showMovableCircle() {}
function hideMovableCircle() {}

function setTransferProgressText(text) {
  const el = byId("transferProgressText");
  if (el) {
    el.textContent = text;
  }
}

function setCurrentFileDetails(name, size) {
  const nameEl = byId("currentFileName");
  const sizeEl = byId("currentFileSize");
  if (nameEl) nameEl.textContent = name || "--";
  if (sizeEl) sizeEl.textContent = size || "--";
}

function updateConnectionStatus(isConnected, peerIp = null) {
  const badge = byId("connectionStatus");
  const connectBtn = byId("connectPeer");
  if (isConnected) {
    if (badge) {
      badge.classList.add("connected");
      badge.textContent = `✓ Connected to ${peerIp}`;
    }
    const statusIndicator = document.querySelector(".status-indicator");
    if (statusIndicator) {
      statusIndicator.classList.add("active");
      statusIndicator.classList.remove("idle");
    }
  } else {
    if (badge) {
      badge.classList.remove("connected");
      badge.textContent = "Disconnected";
    }
    const statusIndicator = document.querySelector(".status-indicator");
    if (statusIndicator) {
      statusIndicator.classList.remove("active");
      statusIndicator.classList.add("idle");
    }
  }
}

// Function to update running status
function updateRunningStatus(isRunning) {
  const badge = byId("transferBadge");
  if (!badge) return;
  badge.style.backgroundColor = "";
  badge.style.color = "";
}

function updateFileCountBadge() {
  const badge = byId("fileCountBadge");
  if (badge) badge.textContent = state.outbox.length;
}

function updateInboxCountBadge(count) {
  const badge = byId("inboxCountBadge");
  if (badge) badge.textContent = count;
}

async function fetchJSON(url, options = {}, timeoutMs = 15000) {
  let timerId = null;
  let customSignal = options.signal;
  let controller = null;

  if (!customSignal) {
    controller = new AbortController();
    customSignal = controller.signal;
    timerId = setTimeout(() => controller.abort(), timeoutMs);
  }

  try {
    const response = await fetch(url, { ...options, signal: customSignal });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.error || "Request failed");
    }
    return data;
  } catch (err) {
    if (err.name === "AbortError") {
      throw new Error("Request timed out. Please check connection and try again.");
    }
    throw err;
  } finally {
    if (timerId) clearTimeout(timerId);
  }
}

function getFileTypeBadge(filename) {
  if (!filename) return { icon: '📁', text: 'FILE', class: 'badge-default' };
  const ext = filename.split('.').pop().toLowerCase();
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'ico'].includes(ext)) {
    return { icon: '🖼️', text: 'IMG', class: 'badge-image' };
  }
  if (['pdf', 'doc', 'docx', 'txt', 'rtf', 'xlsx', 'pptx', 'csv'].includes(ext)) {
    return { icon: '📄', text: 'DOC', class: 'badge-doc' };
  }
  if (['zip', 'rar', 'tar', 'gz', '7z', 'bz2'].includes(ext)) {
    return { icon: '📦', text: 'ZIP', class: 'badge-archive' };
  }
  if (['mp3', 'wav', 'flac', 'aac', 'mp4', 'mkv', 'avi', 'mov', 'webm'].includes(ext)) {
    return { icon: '🎬', text: 'MEDIA', class: 'badge-media' };
  }
  if (['js', 'html', 'css', 'py', 'json', 'ts', 'c', 'cpp', 'java', 'sh', 'md'].includes(ext)) {
    return { icon: '💻', text: 'CODE', class: 'badge-code' };
  }
  return { icon: '📁', text: 'FILE', class: 'badge-default' };
}

function playSuccessChime() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(523.25, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(659.25, ctx.currentTime + 0.1);
    osc.frequency.exponentialRampToValueAtTime(783.99, ctx.currentTime + 0.2);
    gain.gain.setValueAtTime(0.15, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.35);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.35);
  } catch (e) {}
}

function renderOutbox() {
  const list = byId("outboxList");
  list.innerHTML = "";
  if (state.outbox.length === 0) {
    list.innerHTML = '<p class="empty-message">No files in outbox</p>';
  }
  state.outbox.forEach((file) => {
    const li = document.createElement("li");

    const fileInfo = document.createElement("div");
    fileInfo.className = "file-info";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = state.selected.has(file.file_id);
    cb.disabled = file.status === "uploading";
    cb.addEventListener("change", () => {
      if (cb.checked) state.selected.add(file.file_id);
      else state.selected.delete(file.file_id);
    });

    const badgeInfo = getFileTypeBadge(file.name);
    const badgeSpan = document.createElement("span");
    badgeSpan.className = `file-badge-type ${badgeInfo.class}`;
    badgeSpan.textContent = `${badgeInfo.icon} ${badgeInfo.text}`;

    const link = document.createElement("a");
    link.href = "#";
    link.textContent = `${file.name} (${fmtBytes(file.size)})`;
    link.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      saveOutboxFileToDownloads(file.file_id);
    });
    const isDarkMode = document.body.classList.contains('dark-mode');
    if (isDarkMode) {
      link.style.color = '#ffffff';
      link.style.fontWeight = '500';
      link.style.textDecoration = 'none';
      link.addEventListener('mouseenter', () => { link.style.textDecoration = 'underline'; });
      link.addEventListener('mouseleave', () => { link.style.textDecoration = 'none'; });
    } else {
      link.style.color = '#000000';
      link.style.fontWeight = '500';
      link.style.textDecoration = 'none';
      link.addEventListener('mouseenter', () => { link.style.textDecoration = 'underline'; });
      link.addEventListener('mouseleave', () => { link.style.textDecoration = 'none'; });
    }

    fileInfo.appendChild(cb);
    fileInfo.appendChild(badgeSpan);
    fileInfo.appendChild(link);

    if (file.status === "uploading") {
      const statusPill = document.createElement("span");
      statusPill.className = "file-status-pill";
      statusPill.textContent = "Uploading...";
      fileInfo.appendChild(statusPill);
    }

    // Add click handler to entire list item for selection
    li.addEventListener("click", (e) => {
      if (e.target.type !== "checkbox" && e.target.tagName !== "A") {
        cb.checked = !cb.checked;
        if (cb.checked) state.selected.add(file.file_id);
        else state.selected.delete(file.file_id);
      }
    });

    li.appendChild(fileInfo);
    list.appendChild(li);
  });
  updateFileCountBadge();
  const selectAllBtn = byId("selectAllOutbox");
  if (selectAllBtn) {
    selectAllBtn.textContent =
      state.outbox.length && state.selected.size === state.outbox.length
        ? "Clear Selection"
        : "Select All";
  }
}

function renderInbox(files) {
  const list = byId("inboxList");
  const emptyMsg = byId("emptyInboxMessage");
  list.innerHTML = "";

  if (files.length === 0) {
    emptyMsg.style.display = "block";
  } else {
    emptyMsg.style.display = "none";
  }

  files.forEach((file) => {
    const li = document.createElement("li");

    const fileInfo = document.createElement("div");
    fileInfo.className = "file-info";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = state.selectedInbox.has(file.name);
    cb.addEventListener("change", () => {
      if (cb.checked) state.selectedInbox.add(file.name);
      else state.selectedInbox.delete(file.name);
      const selectAllBtn = byId("selectAllInbox");
      if (selectAllBtn) {
        selectAllBtn.textContent =
          state.selectedInbox.size === state.inboxFiles.length
            ? "Clear Selection"
            : "Select All";
      }
    });

    const badgeInfo = getFileTypeBadge(file.name);
    const badgeSpan = document.createElement("span");
    badgeSpan.className = `file-badge-type ${badgeInfo.class}`;
    badgeSpan.textContent = `${badgeInfo.icon} ${badgeInfo.text}`;

    const link = document.createElement("a");
    link.href = "#";
    link.textContent = `${file.name} (${fmtBytes(file.size)})`;
    link.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      saveInboxFileToDownloads(file.name, file.file_id);
    });
    
    // Force correct colors with inline styles
    const isDarkMode = document.body.classList.contains('dark-mode');
    if (isDarkMode) {
      link.style.color = '#ffffff';
      link.style.fontWeight = '500';
      link.style.textDecoration = 'none';
      link.addEventListener('mouseenter', () => { link.style.textDecoration = 'underline'; });
      link.addEventListener('mouseleave', () => { link.style.textDecoration = 'none'; });
    } else {
      link.style.color = '#000000';
      link.style.fontWeight = '500';
      link.style.textDecoration = 'none';
      link.addEventListener('mouseenter', () => { link.style.textDecoration = 'underline'; });
      link.addEventListener('mouseleave', () => { link.style.textDecoration = 'none'; });
    }

    fileInfo.appendChild(cb);
    fileInfo.appendChild(badgeSpan);
    fileInfo.appendChild(link);

    // Individual delete button for this received file
    const removeBtn = document.createElement("button");
    removeBtn.className = "remove-btn";
    removeBtn.title = "Delete this file";
    removeBtn.textContent = "✕";
    removeBtn.addEventListener("click", async (e) => {
      e.preventDefault();
      e.stopPropagation();
      await removeInboxFile(file.file_id || file.name);
    });

    // Add click handler to entire list item for selection
    li.addEventListener("click", (e) => {
      if (e.target.type !== "checkbox" && e.target.tagName !== "A" && !e.target.classList.contains("remove-btn")) {
        cb.checked = !cb.checked;
        if (cb.checked) state.selectedInbox.add(file.name);
        else state.selectedInbox.delete(file.name);
        const selectAllBtn = byId("selectAllInbox");
        if (selectAllBtn) {
          selectAllBtn.textContent =
            state.selectedInbox.size === state.inboxFiles.length
              ? "Clear Selection"
              : "Select All";
        }
      }
    });

    li.appendChild(fileInfo);
    li.appendChild(removeBtn);
    list.appendChild(li);
  });

  const selectAllBtn = byId("selectAllInbox");
  if (selectAllBtn) {
    selectAllBtn.textContent =
      files.length > 0 && state.selectedInbox.size === files.length
        ? "Clear Selection"
        : "Select All";
  }

  updateInboxCountBadge(files.length);
}

async function refreshOutbox() {
  const data = await fetchJSON("/api/outbox");
  state.outbox = data.files || [];
  renderOutbox();
}

async function refreshInbox() {
  const data = await fetchJSON("/api/inbox");
  const files = data.files || [];

  const namesInInbox = new Set(files.map((file) => file.name));
  state.selectedInbox.forEach((name) => {
    if (!namesInInbox.has(name)) {
      state.selectedInbox.delete(name);
    }
  });

  state.inboxFiles = files;
  state.inboxLength = files.length;
  renderInbox(state.inboxFiles);
}

function startInboxAutoRefresh() {
  if (state.inboxRefreshInterval) {
    clearInterval(state.inboxRefreshInterval);
  }

  state.inboxRefreshInterval = setInterval(async () => {
    try {
      await refreshInbox();
    } catch (err) {
      console.warn("Inbox auto-refresh failed:", err);
    }
  }, 3000);
}

async function removeOutboxFile(fileId) {
  if (!confirm("Remove this file from outbox?")) return;
  try {
    await fetchJSON(`/api/outbox/${fileId}`, { method: "DELETE" });
    Toast.success("❌ File Removed");
    setStatus("File removed from outbox.");
    await refreshOutbox();
  } catch (err) {
    Toast.error(`Failed to remove file: ${err.message}`);
    setStatus(`Failed to remove file: ${err.message}`);
  }
}

async function removeInboxFile(identifier) {
  try {
    await fetchJSON(`/api/inbox/${encodeURIComponent(identifier)}`, {
      method: "DELETE",
    });
    state.selectedInbox.delete(identifier);
    Toast.success("❌ File Removed");
    await refreshInbox();
  } catch (err) {
    Toast.error(`Failed to remove file: ${err.message}`);
  }
}

async function deleteSelectedOutbox() {
  const fileIds = [...state.selected];
  if (!fileIds.length) {
    Toast.error("Select at least one outbox file to delete.");
    return;
  }
  if (!confirm("Delete selected outbox files?")) return;

  try {
    await Promise.all(
      fileIds.map((fileId) =>
        fetchJSON(`/api/outbox/${fileId}`, { method: "DELETE" }),
      ),
    );
    state.selected.clear();
    Toast.success("✅ Selected outbox files deleted");
    setStatus("Selected outbox files deleted.");
    await refreshOutbox();
  } catch (err) {
    Toast.error(`Failed to delete selected outbox files: ${err.message}`);
    setStatus(`Failed to delete selected outbox files: ${err.message}`);
  }
}

async function deleteAllOutbox() {
  if (!state.outbox.length) {
    Toast.error("No files in outbox to delete.");
    return;
  }
  if (!confirm("Delete all outbox files and free up Mac storage?")) return;

  try {
    await fetchJSON("/api/outbox/all", { method: "DELETE" });
    await fetchJSON("/api/purge-storage", { method: "POST" });
    state.selected.clear();
    state.outbox = [];
    renderOutbox();
    Toast.success("✅ Outbox & Mac Storage Cleared");
    await refreshOutbox();
  } catch (err) {
    Toast.error(`Failed to delete outbox files: ${err.message}`);
  }
}

function toggleSelectAllOutbox() {
  if (state.selected.size < state.outbox.length) {
    state.outbox.forEach((file) => state.selected.add(file.file_id));
    const selectAllBtn = byId("selectAllOutbox");
    if (selectAllBtn) selectAllBtn.textContent = "Clear Selection";
  } else {
    state.selected.clear();
    const selectAllBtn = byId("selectAllOutbox");
    if (selectAllBtn) selectAllBtn.textContent = "Select All";
  }
  renderOutbox();
}

async function cancelCurrentTransfer() {
  // Clear all state regardless of operation type
  const wasReceiving = state.currentOperation === "receive";
  const wasSending = state.currentOperation === "send";
  const wasUploading = state.currentOperation === "upload";
  
  if (wasUploading && state.uploadXhr) {
    const confirmation = confirm("Cancel the current upload?");
    if (!confirmation) return;
    state.cancelRequested = true;
    state.uploadXhr.abort();
    clearUploadingPlaceholders();
  } else if (state.transferId || wasReceiving) {
    const confirmation = confirm("Cancel the current transfer?");
    if (!confirmation) return;
  }

  // Completely clear all state and stop all processes
  state.cancelRequested = true;
  state.currentOperation = null;
  state.uploadXhr = null;
  state.transferId = null;
  state.cancelRequested = false;
  
  // Clear all intervals
  if (state.monitorInterval) {
    clearInterval(state.monitorInterval);
    state.monitorInterval = null;
  }
  if (state.receiveMonitorInterval) {
    clearInterval(state.receiveMonitorInterval);
    state.receiveMonitorInterval = null;
  }
  
  // Hide all UI elements
  hideTransferSpinner();
  hideTransferProgress();
  hideMovableCircle();
  updateRunningStatus(false);
  
  // Reset UI to idle state
  const cancelBtn = byId("cancelTransfer");
  if (cancelBtn) cancelBtn.disabled = true;
  const transferBadge = byId("transferBadge");
  if (transferBadge) {
    transferBadge.textContent = "Idle";
    transferBadge.className = "status-badge status-idle";
  }
  const transferEta = byId("transferEta");
  if (transferEta) transferEta.textContent = "ETA: --";
  const stats = byId("stats");
  if (stats) stats.innerHTML = `Status: <span class="status-value">idle</span>`;
  setTransferProgressText("Operation cancelled");
  
  // Stop cursor animation
  const statusIndicator = document.querySelector(".status-indicator");
  if (statusIndicator) {
    statusIndicator.classList.remove("active");
    statusIndicator.classList.add("idle");
  }
  
  // Show single appropriate message
  if (wasUploading) {
    Toast.info("⚠️ Upload cancelled");
  } else if (wasSending) {
    Toast.info("⚠️ Send cancelled");
  } else if (wasReceiving) {
    Toast.info("⚠️ Receive cancelled");
  } else {
    Toast.info("⚠️ Operation cancelled");
  }
  
  // Restart receiving monitor to handle new transfers
  setTimeout(() => {
    monitorReceivingFiles();
  }, 1000);
}

async function deleteSelectedInbox() {
  const items = [...state.selectedInbox];
  if (!items.length) {
    Toast.error("Select at least one inbox file to delete.");
    return;
  }
  if (!confirm("Delete selected inbox files?")) return;

  try {
    for (const item of items) {
      await fetchJSON(`/api/inbox/${encodeURIComponent(item)}`, {
        method: "DELETE",
      }).catch(() => {});
    }
    state.selectedInbox.clear();
    Toast.success("✅ Selected inbox files deleted");
    await refreshInbox();
  } catch (err) {
    Toast.error(`Failed to delete selected inbox files: ${err.message}`);
  }
}

async function deleteAllInbox() {
  const data = await fetchJSON("/api/inbox");
  const files = data.files || [];
  if (!files.length) {
    Toast.error("No files in inbox to delete.");
    return;
  }
  if (!confirm("Delete all inbox files?")) return;

  try {
    await fetchJSON("/api/inbox/all", { method: "DELETE" });
    state.selectedInbox.clear();
    Toast.success("✅ All inbox files cleared");
    await refreshInbox();
  } catch (err) {
    Toast.error(`Failed to delete all inbox files: ${err.message}`);
  }
}

function toggleSelectAllInbox() {
  if (state.selectedInbox.size < state.inboxLength) {
    state.inboxFiles.forEach((file) => state.selectedInbox.add(file.name));
    const selectAllBtn = byId("selectAllInbox");
    if (selectAllBtn) selectAllBtn.textContent = "Clear Selection";
  } else {
    state.selectedInbox.clear();
    const selectAllBtn = byId("selectAllInbox");
    if (selectAllBtn) selectAllBtn.textContent = "Select All";
  }
  renderInbox(state.inboxFiles);
}

function openDownloadModal(folder = "inbox") {
  const selectedCount = folder === "outbox" ? state.selected.size : state.selectedInbox.size;
  if (!selectedCount) {
    Toast.error(`Select at least one ${folder} file to download.`);
    return;
  }
  state.currentDownloadFolder = folder;

  const countEl = byId("downloadSelectedCount");
  if (countEl) countEl.textContent = selectedCount;

  const modal = byId("downloadModal");
  if (modal) modal.classList.remove("hidden");
}

function closeDownloadModal() {
  const modal = byId("downloadModal");
  if (modal) modal.classList.add("hidden");
}

async function downloadSelectedAsZip() {
  closeDownloadModal();
  const folder = state.currentDownloadFolder;
  const isOutbox = folder === "outbox";
  const selectedCount = isOutbox ? state.selected.size : state.selectedInbox.size;

  if (!selectedCount) {
    Toast.error("Select at least one file to download.");
    return;
  }

  Toast.info(`📦 Compiling ${selectedCount} file(s) into ZIP archive...`);

  try {
    const payload = isOutbox
      ? { folder: "outbox", file_ids: [...state.selected] }
      : { folder: "inbox", filenames: [...state.selectedInbox] };

    const res = await fetch("/api/download-zip", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || "Failed to create ZIP");
    }

    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = isOutbox ? "flashdrop_outbox_files.zip" : "flashdrop_inbox_files.zip";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);

    Toast.success(`📦 ZIP Archive downloaded! (${selectedCount} files)`);

    if (!isOutbox) {
      const toDelete = [...state.selectedInbox];
      setTimeout(async () => {
        for (const name of toDelete) {
          await fetchJSON(`/api/inbox/${encodeURIComponent(name)}`, { method: "DELETE" }).catch(() => {});
        }
        state.selectedInbox.clear();
        await refreshInbox();
      }, 1000);
    }
  } catch (err) {
    Toast.error(`Failed to download ZIP: ${err.message}`);
  }
}

async function downloadSelectedIndividually() {
  closeDownloadModal();
  const folder = state.currentDownloadFolder;
  const isOutbox = folder === "outbox";

  if (isOutbox) {
    const fileIds = [...state.selected];
    if (!fileIds.length) {
      Toast.error("Select at least one file to download.");
      return;
    }
    Toast.info(`📁 Starting downloads for ${fileIds.length} file(s)...`);
    for (let i = 0; i < fileIds.length; i++) {
      saveOutboxFileToDownloads(fileIds[i]);
      if (i < fileIds.length - 1) {
        await new Promise((r) => setTimeout(r, 200));
      }
    }
    Toast.success(`Downloaded ${fileIds.length} outbox file(s)`);
  } else {
    const files = [...state.selectedInbox];
    if (!files.length) {
      Toast.error("Select at least one file to download.");
      return;
    }
    Toast.info(`📁 Starting downloads for ${files.length} file(s)...`);
    for (let i = 0; i < files.length; i++) {
      saveInboxFileToDownloads(files[i]);
      if (i < files.length - 1) {
        await new Promise((r) => setTimeout(r, 200));
      }
    }
    state.selectedInbox.clear();
    Toast.success(`Downloaded ${files.length} inbox file(s)`);
  }
}

async function uploadSelected(files) {
  if (!files.length) return;

  const statusIndicator = document.querySelector(".status-indicator");
  if (statusIndicator) {
    statusIndicator.classList.remove("idle");
    statusIndicator.classList.add("active");
  }

  const fileArray = Array.from(files);
  const totalFiles = fileArray.length;
  state.currentOperation = "upload";
  state.uploadXhr = null;
  state.lastProgressPercent = 0;
  state.transferTotalSize = fileArray.reduce((sum, f) => sum + f.size, 0);
  state.transferStartTime = Date.now();
  state.transferDetailsVisible = true;

  const transferDetails = byId("transferDetails");
  if (transferDetails) transferDetails.style.display = "block";
  const totalFileSize = byId("totalFileSize");
  if (totalFileSize) totalFileSize.textContent = fmtBytes(state.transferTotalSize);
  const filesCompleted = byId("filesCompleted");
  if (filesCompleted) filesCompleted.textContent = `0 / ${totalFiles}`;
  setCurrentFileDetails(`0 / ${totalFiles} files`, fmtBytes(state.transferTotalSize));

  const transferBadge = byId("transferBadge");
  if (transferBadge) {
    transferBadge.textContent = "Uploading";
    transferBadge.className = "status-badge status-sending";
  }
  updateRunningStatus(true);
  const cancelBtn = byId("cancelTransfer");
  if (cancelBtn) cancelBtn.disabled = false;
  showTransferProgress();

  Toast.info(`📁 Uploading ${totalFiles} file(s) to outbox...`);

  // Batch upload configuration (up to 20 files per FormData request)
  const BATCH_SIZE = 20;
  const batches = [];
  for (let i = 0; i < totalFiles; i += BATCH_SIZE) {
    batches.push(fileArray.slice(i, i + BATCH_SIZE));
  }

  let completedCount = 0;
  const overallUploadedBytes = { value: 0 };

  for (let bIndex = 0; bIndex < batches.length; bIndex++) {
    const currentBatch = batches[bIndex];
    try {
      const batchFiles = await uploadBatchFiles(
        currentBatch,
        bIndex + 1,
        batches.length,
        completedCount,
        totalFiles,
        state.transferTotalSize,
        overallUploadedBytes
      );
      completedCount += currentBatch.length;
      if (filesCompleted) filesCompleted.textContent = `${completedCount} / ${totalFiles}`;

      // IMMEDIATELY push uploaded files into outbox state and render DOM instantly!
      if (batchFiles && Array.isArray(batchFiles) && batchFiles.length > 0) {
        batchFiles.forEach((file) => {
          const fid = file.file_id || file.id;
          if (fid && !state.outbox.some((item) => (item.file_id || item.id) === fid)) {
            state.outbox.push(file);
          }
        });
        renderOutbox();
      }
    } catch (err) {
      state.currentOperation = null;
      state.uploadXhr = null;
      updateRunningStatus(false);
      Toast.error(`Upload failed: ${err.message}`);

      renderOutbox();
      refreshOutbox().catch(() => {});
      if (cancelBtn) cancelBtn.disabled = true;
      const fileInput = byId("fileInput");
      if (fileInput) fileInput.value = "";
      return;
    }
  }

  state.currentOperation = null;
  state.uploadXhr = null;
  updateRunningStatus(false);

  // Instant render + background refresh
  renderOutbox();
  refreshOutbox().catch(() => {});
  playSuccessChime();

  if (totalFiles > 0) {
    markTransferCompleted(state.transferTotalSize, totalFiles, `Upload Complete — ${totalFiles} file(s) added to outbox (${fmtBytes(state.transferTotalSize)})`);
    if (cancelBtn) cancelBtn.disabled = true;
    const fileInput = byId("fileInput");
    if (fileInput) fileInput.value = "";
  }
}

async function uploadBatchFiles(fileBatch, batchIndex, totalBatches, overallCompletedCount, totalFiles, overallTotalBytes, overallUploadedBytesRef) {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    fileBatch.forEach((f) => form.append("files", f));

    let batchUploadedSize = 0;
    const batchTotalSize = fileBatch.reduce((sum, f) => sum + f.size, 0);

    const xhr = new XMLHttpRequest();
    state.uploadXhr = xhr;

    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) {
        batchUploadedSize = event.loaded;
        const currentOverallBytes = Math.min(overallTotalBytes, overallUploadedBytesRef.value + batchUploadedSize);
        const elapsed = Math.max((Date.now() - state.transferStartTime) / 1000, 0.001);
        const speed = currentOverallBytes / elapsed;
        const remainingBytes = Math.max(overallTotalBytes - currentOverallBytes, 0);
        const etaSeconds = speed > 0 ? Math.ceil(remainingBytes / speed) : null;

        let etaText = "ETA: --";
        if (etaSeconds !== null && Number.isFinite(etaSeconds)) {
          const m = Math.floor(etaSeconds / 60);
          const s = etaSeconds % 60;
          etaText = m > 0 ? `ETA: ${m}m ${s}s` : `ETA: ${s}s`;
        }

        const pct = Math.min(100, (currentOverallBytes / Math.max(overallTotalBytes, 1)) * 100);
        const currentDoneCount = overallCompletedCount + Math.min(fileBatch.length, Math.ceil((event.loaded / Math.max(event.total, 1)) * fileBatch.length));
        const filesText = `${currentDoneCount} / ${totalFiles}`;
        
        updateProgressDisplay(pct, speed, currentOverallBytes, overallTotalBytes, etaText, filesText);
        setTransferProgressText(`Uploading ${currentDoneCount}/${totalFiles} file(s)`);
      }
    });

    xhr.addEventListener("load", () => {
      state.uploadXhr = null;
      if (xhr.status === 200) {
        try {
          const data = JSON.parse(xhr.responseText);
          if (data.ok) {
            overallUploadedBytesRef.value += batchTotalSize;
            resolve(data.files || []);
          } else {
            reject(new Error(data.error || "Upload batch failed"));
          }
        } catch (err) {
          reject(err);
        }
      } else {
        reject(new Error(`Upload failed: HTTP ${xhr.status}`));
      }
    });

    xhr.addEventListener("error", () => {
      state.uploadXhr = null;
      reject(new Error("Network error during batch upload"));
    });

    xhr.addEventListener("abort", () => {
      state.uploadXhr = null;
      reject(new Error("Upload cancelled"));
    });

    xhr.open("POST", "/api/upload", true);
    xhr.send(form);
  });
}

function clearUploadingPlaceholders() {
  state.outbox = state.outbox.filter((item) => item.status !== "uploading");
  renderOutbox();
}

async function connectPeer() {
  const peerIpInput = byId("peerIp").value.trim();

  if (!peerIpInput) {
    Toast.error("Please enter receiver IP");
    return;
  }

  // Clean IP address and extract optional port if user pasted e.g. 192.168.1.8:5000 or http://192.168.1.8:5000
  let cleanIp = peerIpInput.replace(/^https?:\/\//i, "").split("/")[0];
  let customPort = null;
  if (cleanIp.includes(":")) {
    const parts = cleanIp.split(":");
    cleanIp = parts[0];
    customPort = parseInt(parts[1], 10);
  }

  const connectBtn = byId("connectPeer");
  setButtonLoading(connectBtn, true);

  try {
    const payload = { ip: cleanIp, peer_ip: cleanIp };
    if (customPort && !isNaN(customPort)) {
      payload.app_port = customPort;
    }

    const res = await fetchJSON("/api/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (res.ok) {
      state.peerIp = res.peer_ip || cleanIp;
      state.peerAppPort = res.peer ? res.peer.app_port : (customPort || 5000);
      state.peerTcpPort = res.peer ? res.peer.tcp_port : 9009;
      updateConnectionStatus(true, state.peerIp);
      Toast.success(`Connected to peer ${state.peerIp}`);
    } else {
      updateConnectionStatus(false);
      Toast.error(`Connection failed: ${res.error || "Peer unreachable"}`);
    }
  } catch (err) {
    updateConnectionStatus(false);
    Toast.error(`Connection failed: ${err.message}`);
  } finally {
    setButtonLoading(connectBtn, false);
  }
}

async function sendFiles() {
  if (state.currentOperation === "send" || state.currentOperation === "upload") {
    Toast.info("A transfer is already in progress.");
    return;
  }

  const selectedItems = state.outbox.filter((item) =>
    state.selected.has(item.file_id),
  );

  if (!state.peerIp) {
    Toast.error("Connect to a peer first.");
    return;
  }

  if (selectedItems.length === 0) {
    Toast.error("Select at least one file from Outbox to send.");
    return;
  }

  state.currentOperation = "send";
  state.transferStartTime = Date.now();
  state.cancelRequested = false;
  state.transferTotalSize = selectedItems.reduce(
    (sum, item) => sum + (item.size || 0),
    0,
  );

  const statusIndicator = document.querySelector(".status-indicator");
  if (statusIndicator) {
    statusIndicator.classList.remove("idle");
    statusIndicator.classList.add("active");
  }

  const sendBtn = byId("sendFiles");
  setButtonLoading(sendBtn, true);
  updateRunningStatus(true);

  try {
    const res = await fetchJSON("/api/send", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        peer_ip: state.peerIp,
        tcp_port: state.peerTcpPort || 9009,
        file_ids: selectedItems.map((item) => item.file_id),
        files: selectedItems.map((item) => ({
          file_id: item.file_id,
          filename: item.name,
          name: item.name,
          path: item.stored_path,
          size: item.size,
        })),
      }),
    });

    if (!res.ok) {
      updateRunningStatus(false);
      Toast.error(`Send failed: ${res.error}`);
      setStatus(`Send failed: ${res.error}`);
      return;
    }

    state.transferId = res.transfer_id;
    state.monitoringTransferId = null;

    Toast.info("📤 Transfer started");
    state.selected.clear();
    renderOutbox();
    monitorTransfer();
  } catch (err) {
    Toast.error(`Send failed: ${err.message}`);
    updateRunningStatus(false);
  } finally {
    setButtonLoading(sendBtn, false);
  }
}

function setProgressBubblePosition(pct) {
  const progressText = byId("progressPercent");
  if (!progressText) return;

  const normalized = normalizePercent(pct);
  progressText.style.left = `${normalized}%`;

  if (normalized <= 4) {
    progressText.style.transform = "translateX(0) translateY(-50%)";
    progressText.classList.remove("end");
  } else if (normalized >= 96) {
    progressText.style.transform = "translateX(-100%) translateY(-50%)";
    progressText.classList.add("end");
  } else {
    progressText.style.transform = "translateX(-50%) translateY(-50%)";
    progressText.classList.remove("end");
  }
}

let _isTransferCheckInProgress = false;
async function monitorTransfer() {
  if (!state.transferId) return;

  if (
    state.monitoringTransferId === state.transferId &&
    state.monitorInterval
  ) {
    return;
  }

  if (state.monitorInterval) {
    clearInterval(state.monitorInterval);
  }

  state.monitoringTransferId = state.transferId;
  state.transferCompleted = false;
  state.lastProgressPercent = 0;

  byId("transferDetails").style.display = "block";

  state.monitorInterval = setInterval(async () => {
    if (_isTransferCheckInProgress) return;
    _isTransferCheckInProgress = true;
    try {
      const data = await fetchJSON(`/api/transfers/${state.transferId}`);
      const t = data.transfer;
      let pct = 0;
      if (t.bytes_total > 0 && Number.isFinite(t.bytes_sent)) {
        if (t.status === "completed") {
          pct = 100;
        } else if (t.bytes_sent >= t.bytes_total) {
          pct = 99;
        } else {
          pct = Math.min(98, Math.floor((t.bytes_sent / t.bytes_total) * 98));
        }
      }

      pct = Math.max(pct, state.lastProgressPercent);
      state.lastProgressPercent = pct;

      const elapsed = state.transferStartTime
        ? Math.max((Date.now() - state.transferStartTime) / 1000, 0.001)
        : 0.001;
      const speedBps = t.speed_mbps ? t.speed_mbps * 1024 * 1024 : (t.bytes_sent / elapsed);
      const remainingBytes = Math.max(t.bytes_total - t.bytes_sent, 0);
      const etaSeconds = t.eta_seconds !== null && t.eta_seconds !== undefined ? t.eta_seconds : (speedBps > 0 ? Math.ceil(remainingBytes / speedBps) : null);

      let etaText = "ETA: --";
      if (etaSeconds !== null && Number.isFinite(etaSeconds) && etaSeconds >= 0) {
        const m = Math.floor(etaSeconds / 60);
        const s = Math.ceil(etaSeconds % 60);
        etaText = m > 0 ? `ETA: ${m}m ${s}s` : `ETA: ${s}s`;
      }

      const filesText = `${t.current_file_index || 1} / ${t.files?.length || 1}`;
      updateProgressDisplay(pct, speedBps, t.bytes_sent, t.bytes_total, etaText, filesText);

      const currentStatus =
        t.status === "running" &&
        t.bytes_total > 0 &&
        t.bytes_sent >= t.bytes_total
          ? "Finalizing"
          : t.status;
      const fileName = t.current_file_name || (t.files && t.files.length === 1 ? t.files[0].name : `${t.files?.length || 0} file(s)`);
      setTransferProgressText(`Sending ${fileName}`);

      byId("transferBadge").textContent = currentStatus.replace(
        /(^\w|\s\w)/g,
        (c) => c.toUpperCase(),
      );
      byId("transferBadge").className = `status-badge status-${t.status}`;
      byId("cancelTransfer").disabled = t.status !== "running";

      if (
        t.status === "completed" ||
        t.status === "failed" ||
        t.status === "cancelled"
      ) {
        if (state.transferCompleted) {
          return;
        }
        state.transferCompleted = true;

        clearInterval(state.monitorInterval);
        state.monitorInterval = null;
        byId("cancelTransfer").disabled = true;

        if (t.status === "failed") {
          hideTransferSpinner();
          state.currentOperation = null;
          state.cancelRequested = false;
          updateRunningStatus(false);
          const sendBtn = byId("sendFiles");
          if (sendBtn) setButtonLoading(sendBtn, false);
          if (t.error && !t.error.includes('received') && !t.error.includes('completed')) {
            Toast.error(`❌ Transfer failed: ${t.error}`);
            setStatus(`Transfer failed: ${t.error}`);
          }
          byId("transferEta").textContent = "ETA: --";
        } else if (t.status === "cancelled") {
          hideTransferSpinner();
          state.currentOperation = null;
          state.cancelRequested = false;
          updateRunningStatus(false);
          const sendBtn = byId("sendFiles");
          if (sendBtn) setButtonLoading(sendBtn, false);
          const statusIndicator = document.querySelector(".status-indicator");
          if (statusIndicator) {
            statusIndicator.classList.remove("active");
            statusIndicator.classList.add("idle");
          }
          Toast.info(`⚠️ Transfer cancelled`);
          setStatus(`Transfer cancelled by user.`);
          byId("transferEta").textContent = "ETA: --";
        } else {
          const timeTaken = state.transferStartTime
            ? Math.round((Date.now() - state.transferStartTime) / 1000)
            : 0;
          const minutes = Math.floor(timeTaken / 60);
          const seconds = timeTaken % 60;
          const timeString =
            minutes > 0 ? `${minutes}m ${seconds}s` : `${seconds}s`;

          state.currentOperation = null;
          state.cancelRequested = false;
          updateRunningStatus(false);
          const sendBtn = byId("sendFiles");
          if (sendBtn) setButtonLoading(sendBtn, false);
          
          const statusIndicator = document.querySelector(".status-indicator");
          if (statusIndicator) {
            statusIndicator.classList.remove("active");
            statusIndicator.classList.add("idle");
          }

          await refreshOutbox();
          await refreshInbox();
          playSuccessChime();
          markTransferCompleted(t.bytes_total || state.transferTotalSize, t.files?.length || 1, `Transfer Completed in ${timeString} 🎉`);
          Toast.success(`Transfer completed in ${timeString}`);
          setStatus(
            `Transfer completed in ${timeString}. Total: ${fmtBytes(state.transferTotalSize)}`,
          );
        }

        const finalPct = t.status === "completed" ? 100 : Number(pct);
        updateProgressDisplay(finalPct, speedBps, t.bytes_sent, t.bytes_total, "ETA: Done", filesText);
      }
    } catch (err) {
      clearInterval(state.monitorInterval);
      state.monitorInterval = null;
      state.currentOperation = null;
      state.monitoringTransferId = null;
      updateRunningStatus(false);
      hideTransferSpinner();
      const cancelBtn = byId("cancelTransfer");
      if (cancelBtn) cancelBtn.disabled = true;
      const sendBtn = byId("sendFiles");
      if (sendBtn) setButtonLoading(sendBtn, false);
    } finally {
      _isTransferCheckInProgress = false;
    }
  }, 1000);
}

let _isReceivingCheckInProgress = false;
function monitorReceivingFiles() {
  if (state.receiveMonitorInterval) return;

  state.lastProgressPercent = 0;

  state.receiveMonitorInterval = setInterval(async () => {
    if (_isReceivingCheckInProgress) return;
    _isReceivingCheckInProgress = true;
    try {
      const response = await fetch("/api/receiving");
      const data = await response.json();
      const progress = data.progress || [];

      if (progress.length === 0) {
        if (state.currentOperation === "receive") {
          updateRunningStatus(false);
          state.currentOperation = null;
          state.transferId = null;
          const cancelBtn = byId("cancelTransfer");
          if (cancelBtn) cancelBtn.disabled = true;
          
          const statusIndicator = document.querySelector(".status-indicator");
          if (statusIndicator) {
            statusIndicator.classList.remove("active");
            statusIndicator.classList.add("idle");
          }
          
          await refreshInbox();

          playSuccessChime();
          markTransferCompleted(state.lastReceiveTotalBytes || 0, state.lastReceiveFileCount || 1, "Receive Complete — File Ready in Inbox 🎉");
          setStatus("✅ Receive complete - File ready in inbox");
        } else if (state.currentOperation === "send") {
          await refreshInbox();
          await refreshOutbox();
        } else {
          const badge = byId("transferBadge");
          if (badge && badge.textContent === "Receiving") {
            markTransferCompleted(0, 0);
          }
        }
        return;
      }

      // Check if all files in progress list have finished
      const allDone = progress.every((p) => p.bytes_total > 0 && p.bytes_received >= p.bytes_total);
      if (allDone && progress.length > 0) {
        await refreshInbox();
        await refreshOutbox();
        if (state.currentOperation === "receive") {
          updateRunningStatus(false);
          state.currentOperation = null;
          state.transferId = null;
          const cancelBtn = byId("cancelTransfer");
          if (cancelBtn) cancelBtn.disabled = true;

          const statusIndicator = document.querySelector(".status-indicator");
          if (statusIndicator) {
            statusIndicator.classList.remove("active");
            statusIndicator.classList.add("idle");
          }

          playSuccessChime();
          markTransferCompleted(
            progress.reduce((acc, p) => acc + (p.bytes_total || 0), 0),
            progress.length,
            "Receive Complete — File Ready in Inbox 🎉"
          );
          setStatus("✅ Receive complete - File ready in inbox");
        }
        return;
      }

      // If active send operation is running on this instance, do not hijack state or HUD
      if (state.currentOperation === "send") {
        return;
      }

      if (state.currentOperation !== "receive") {
        state.transferStartTime = Date.now();
        setStatus(`📥 Receiving ${progress[0].file_name}`);
      }
      state.currentOperation = "receive";
      state.receiveTransfers = progress;
      const cancelBtn = byId("cancelTransfer");
      if (cancelBtn) cancelBtn.disabled = false;
      const badge = byId("transferBadge");
      if (badge) {
        badge.textContent = "Receiving";
        badge.className = "status-badge status-sending";
      }
      updateRunningStatus(true);
      byId("transferDetails").style.display = "block";
      showTransferSpinner();
      showTransferProgress();

      const file = progress[0];
      state.transferId = file.transfer_id;
      state.lastReceiveTotalBytes = file.bytes_total || 0;
      state.lastReceiveFileCount = progress.length || 1;

      const bytesRecv = file.bytes_received || 0;
      const bytesTot = file.bytes_total || 0;
      
      let pct = 0;
      if (bytesTot > 0) {
        if (bytesRecv >= bytesTot) {
          pct = 99; // Finalizing on disk
        } else {
          pct = Math.min(98, Math.floor((bytesRecv / bytesTot) * 98));
        }
      }
      pct = Math.max(pct, state.lastProgressPercent);
      state.lastProgressPercent = pct;

      const speedMb = file.speed_mbps || 0;
      const speedBps = speedMb * 1024 * 1024;
      const etaSeconds = file.eta_seconds;

      let etaText = "ETA: --";
      if (etaSeconds !== null && etaSeconds !== undefined && Number.isFinite(etaSeconds) && etaSeconds >= 0) {
        const m = Math.floor(etaSeconds / 60);
        const s = Math.ceil(etaSeconds % 60);
        etaText = m > 0 ? `ETA: ${m}m ${s}s` : `ETA: ${s}s`;
      }

      const filesText = `1 / ${progress.length || 1}`;
      updateProgressDisplay(pct, speedBps, bytesRecv, bytesTot, etaText, filesText);
      setTransferProgressText(`Receiving ${file.file_name}`);

      if (bytesRecv >= bytesTot) {
        refreshInbox().catch(() => {});
      }
    } catch (err) {
      // ignore transient receive polling errors
    } finally {
      _isReceivingCheckInProgress = false;
    }
  }, 1000);
}

function configureDropzone() {
  console.log("Configuring dropzone...");
  const zone = byId("dropzone");
  const fileInput = byId("fileInput");
  
  console.log("Dropzone element:", zone);
  console.log("File input element:", fileInput);

  if (!zone || !fileInput) {
    console.error("Dropzone or file input elements not found!");
    return;
  }

  zone.addEventListener("click", (e) => {
    console.log("Dropzone clicked");
    e.preventDefault();
    e.stopPropagation();
    fileInput.click();
  });

  zone.addEventListener("touchend", (e) => {
    console.log("Dropzone touchend");
    e.preventDefault();
    e.stopPropagation();
    fileInput.click();
  });

  zone.addEventListener("dragover", (event) => {
    event.preventDefault();
    event.stopPropagation();
    zone.classList.add("dragover");
  });

  zone.addEventListener("dragenter", (event) => {
    event.preventDefault();
    zone.classList.add("dragover");
  });

  zone.addEventListener("dragleave", () => {
    zone.classList.remove("dragover");
  });

  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    event.stopPropagation();
    zone.classList.remove("dragover");
    if (event.dataTransfer && event.dataTransfer.files) {
      uploadSelected(event.dataTransfer.files);
    }
  });

  fileInput.addEventListener("change", (event) => {
    if (event.target.files && event.target.files.length > 0) {
      uploadSelected(event.target.files);
    }
  });
}

function configureCopyButton() {
  const copyBtn = byId("copyUrlBtn");
  const urlBox = byId("localUrl");

  if (copyBtn) {
    copyBtn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      let ip = state.localIp;
      if (!ip && urlBox) {
        let text = urlBox.textContent.trim();
        text = text.replace(/^https?:\/\//i, "").split("/")[0].split(":")[0];
        ip = text;
      }
      window.copyToClipboard(ip, "📋 IP Address Copied to Clipboard");
    });
  }
}

async function bootstrap() {
  const data = await fetchJSON("/api/local-info");
  state.localIp = data.ip;
  state.localAppPort = data.app_port;
  state.localTcpPort = data.tcp_port;
  const hostUrl = `http://${data.ip}:${data.app_port}`;
  byId("localUrl").textContent = hostUrl;

  const localAppPortEl = byId("localAppPort");
  const localTcpPortEl = byId("localTcpPort");
  if (localAppPortEl) localAppPortEl.textContent = data.app_port;
  if (localTcpPortEl) localTcpPortEl.textContent = data.tcp_port;

  const urlListDiv = byId("urlList");
  if (urlListDiv) {
    urlListDiv.innerHTML = "";
    if (data.ip && data.app_port) {
      const urlItem = document.createElement("div");
      urlItem.className = "url-item";
      urlItem.innerHTML = `
        <code>http://${data.ip}:${data.app_port}</code>
        <button class="copy-btn btn-sm" title="Copy IP" onclick="window.copyToClipboard('${data.ip}', '📋 IP Address Copied to Clipboard')">📋 Copy IP</button>
      `;
      urlListDiv.appendChild(urlItem);
    }
  }

  await refreshOutbox();
  await refreshInbox();
  Toast.info("✨ FlashDrop Ready - Waiting for peer connection");

  startInboxAutoRefresh();
  monitorReceivingFiles();
}

function configureThemeToggle() {
  const themeToggle = byId("themeToggle");
  const themeIcon = themeToggle?.querySelector(".theme-icon");
  const themeText = themeToggle?.querySelector(".theme-text");
  
  // Load saved theme or default to light mode
  const savedTheme = localStorage.getItem("theme") || "light";
  if (savedTheme === "dark") {
    document.body.classList.add("dark-mode");
    if (themeIcon) themeIcon.textContent = "☀️";
    if (themeText) themeText.textContent = "Light Mode";
  }
  
  themeToggle?.addEventListener("click", () => {
    const isDark = document.body.classList.toggle("dark-mode");
    if (themeIcon) themeIcon.textContent = isDark ? "☀️" : "🌙";
    if (themeText) themeText.textContent = isDark ? "Light Mode" : "Night Shift";
    localStorage.setItem("theme", isDark ? "dark" : "light");
  });
}

window.copyToClipboard = function (text, message = "📋 Copied to Clipboard") {
  if (!text) return;
  const cleanText = text.trim();

  if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
    navigator.clipboard
      .writeText(cleanText)
      .then(() => {
        Toast.success(message);
      })
      .catch(() => {
        fallbackCopyText(cleanText, message);
      });
  } else {
    fallbackCopyText(cleanText, message);
  }
};

function fallbackCopyText(text, message = "📋 Copied to Clipboard") {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.style.position = "fixed";
  textarea.style.top = "0";
  textarea.style.left = "0";
  textarea.style.width = "2em";
  textarea.style.height = "2em";
  textarea.style.padding = "0";
  textarea.style.border = "none";
  textarea.style.outline = "none";
  textarea.style.boxShadow = "none";
  textarea.style.background = "transparent";
  textarea.setAttribute("readonly", "");
  document.body.appendChild(textarea);

  textarea.focus();
  textarea.select();
  textarea.setSelectionRange(0, 999999);

  let success = false;
  try {
    success = document.execCommand("copy");
  } catch (e) {
    success = false;
  }
  document.body.removeChild(textarea);

  if (success) {
    Toast.success(message);
  } else {
    window.prompt("Copy manually:", text);
  }
}

window.addEventListener("DOMContentLoaded", () => {
  configureDropzone();
  configureCopyButton();
  configureThemeToggle();

  // Show All IPs button
  const showAllIpsBtn = byId("showAllIps");
  if (showAllIpsBtn) {
    showAllIpsBtn.addEventListener("click", async () => {
      const allIpsBox = byId("allIpsBox");
      if (!allIpsBox) return;

      if (allIpsBox.style.display === "none" || !allIpsBox.style.display) {
        try {
          const res = await fetch("/api/local-info");
          const data = await res.json();
          const ips = data.all_ips || [];
          const port = data.app_port || 5000;
          
          if (!ips.length) {
            allIpsBox.innerHTML = "<p style='color: #64748b; margin-top: 6px;'>No additional network IPs found</p>";
          } else {
            allIpsBox.innerHTML = ips
              .map(
                (ip) =>
                  `<div style="margin-bottom:6px; display:flex; gap:8px; align-items:center;"><code>http://${ip}:${port}</code> <button class='copy-btn btn-sm' onclick='window.copyToClipboard("${ip}", "📋 IP Address Copied to Clipboard")' title="Copy IP">📋 Copy IP</button></div>`
              )
              .join("");
          }
          allIpsBox.style.display = "block";
          showAllIpsBtn.textContent = "Hide All IPs";
        } catch (e) {
          Toast.error("Failed to load network IPs");
        }
      } else {
        allIpsBox.style.display = "none";
        showAllIpsBtn.textContent = "Show All IPs";
      }
    });
  }

  // Connect & Send buttons
  const connectBtn = byId("connectPeer");
  if (connectBtn) {
    connectBtn.addEventListener("click", connectPeer);
    addButtonClickAnimation(connectBtn);
  }

  const sendBtn = byId("sendFiles");
  if (sendBtn) {
    sendBtn.addEventListener("click", sendFiles);
    addButtonClickAnimation(sendBtn);
  }

  // Outbox control buttons
  const downloadSelectedOutboxBtn = byId("downloadSelectedOutbox");
  if (downloadSelectedOutboxBtn) {
    downloadSelectedOutboxBtn.addEventListener("click", () => openDownloadModal("outbox"));
  }

  const deleteSelectedOutboxBtn = byId("deleteSelectedOutbox");
  if (deleteSelectedOutboxBtn) deleteSelectedOutboxBtn.addEventListener("click", deleteSelectedOutbox);

  const deleteAllOutboxBtn = byId("deleteAllOutbox");
  if (deleteAllOutboxBtn) deleteAllOutboxBtn.addEventListener("click", deleteAllOutbox);

  const selectAllOutboxBtn = byId("selectAllOutbox");
  if (selectAllOutboxBtn) selectAllOutboxBtn.addEventListener("click", toggleSelectAllOutbox);

  const refreshOutboxBtn = byId("refreshOutbox");
  if (refreshOutboxBtn) {
    refreshOutboxBtn.addEventListener("click", async () => {
      try {
        await refreshOutbox();
        Toast.info("🔄 Outbox refreshed");
      } catch (err) {
        Toast.error("Failed to refresh outbox");
      }
    });
  }

  // Inbox control buttons
  const selectAllInboxBtn = byId("selectAllInbox");
  if (selectAllInboxBtn) selectAllInboxBtn.addEventListener("click", toggleSelectAllInbox);

  const downloadSelectedInboxBtn = byId("downloadSelectedInbox");
  if (downloadSelectedInboxBtn) {
    downloadSelectedInboxBtn.addEventListener("click", () => openDownloadModal("inbox"));
  }

  // Download Modal controls
  const closeDownloadModalBtn = byId("closeDownloadModal");
  const downloadModal = byId("downloadModal");
  if (closeDownloadModalBtn && downloadModal) {
    closeDownloadModalBtn.addEventListener("click", closeDownloadModal);
    downloadModal.addEventListener("click", (e) => {
      if (e.target === downloadModal) closeDownloadModal();
    });
  }

  const downloadAsZipBtn = byId("downloadAsZipBtn");
  if (downloadAsZipBtn) downloadAsZipBtn.addEventListener("click", downloadSelectedAsZip);

  const downloadIndividuallyBtn = byId("downloadIndividuallyBtn");
  if (downloadIndividuallyBtn) downloadIndividuallyBtn.addEventListener("click", downloadSelectedIndividually);

  const deleteSelectedInboxBtn = byId("deleteSelectedInbox");
  if (deleteSelectedInboxBtn) deleteSelectedInboxBtn.addEventListener("click", deleteSelectedInbox);

  const deleteAllInboxBtn = byId("deleteAllInbox");
  if (deleteAllInboxBtn) deleteAllInboxBtn.addEventListener("click", deleteAllInbox);

  const refreshInboxBtn = byId("refreshInbox");
  if (refreshInboxBtn) {
    refreshInboxBtn.addEventListener("click", async () => {
      try {
        await refreshInbox();
        Toast.info("🔄 Inbox refreshed");
      } catch (err) {
        Toast.error("Failed to refresh inbox");
      }
    });
  }

  const cancelTransferBtn = byId("cancelTransfer");
  if (cancelTransferBtn) cancelTransferBtn.addEventListener("click", cancelCurrentTransfer);

  // QR Code Modal handling
  const openQrBtn = byId("openQrBtn");
  const closeQrModalBtn = byId("closeQrModal");
  const qrModal = byId("qrModal");
  const qrCodeImg = byId("qrCodeImg");
  const qrCanvas = byId("qrCanvas");
  const copyQrUrlBtn = byId("copyQrUrlBtn");
  const openQrUrlLink = byId("openQrUrlLink");

  if (openQrBtn && qrModal) {
    openQrBtn.addEventListener("click", () => {
      let hostUrlText = byId("localUrl") ? byId("localUrl").textContent.trim() : "";
      if (!hostUrlText.startsWith("http://") && !hostUrlText.startsWith("https://")) {
        hostUrlText = `http://${hostUrlText}`;
      }

      const qrUrlText = byId("qrUrlText");
      if (qrUrlText) qrUrlText.textContent = hostUrlText;
      if (openQrUrlLink) openQrUrlLink.href = hostUrlText;

      // Render high quality QR code for Google Lens / Camera auto-detection
      if (qrCanvas && window.QRCode) {
        qrCanvas.innerHTML = "";
        qrCanvas.style.display = "block";
        if (qrCodeImg) qrCodeImg.style.display = "none";
        try {
          QRCode.toCanvas(hostUrlText, { width: 260, margin: 2 }, function (err, canvas) {
            if (!err && canvas) {
              qrCanvas.appendChild(canvas);
            } else if (qrCodeImg) {
              qrCanvas.style.display = "none";
              qrCodeImg.style.display = "block";
              qrCodeImg.src = `https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=${encodeURIComponent(hostUrlText)}`;
            }
          });
        } catch (e) {
          if (qrCodeImg) {
            qrCanvas.style.display = "none";
            qrCodeImg.style.display = "block";
            qrCodeImg.src = `https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=${encodeURIComponent(hostUrlText)}`;
          }
        }
      } else if (qrCodeImg) {
        if (qrCanvas) qrCanvas.style.display = "none";
        qrCodeImg.style.display = "block";
        qrCodeImg.src = `https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=${encodeURIComponent(hostUrlText)}`;
      }

      qrModal.classList.remove("hidden");
    });
  }

  if (copyQrUrlBtn) {
    copyQrUrlBtn.addEventListener("click", () => {
      const qrUrlText = byId("qrUrlText");
      if (qrUrlText) window.copyToClipboard(qrUrlText.textContent.trim(), "📋 URL Copied to Clipboard");
    });
  }

  if (closeQrModalBtn && qrModal) {
    closeQrModalBtn.addEventListener("click", () => {
      qrModal.classList.add("hidden");
    });
    qrModal.addEventListener("click", (e) => {
      if (e.target === qrModal) qrModal.classList.add("hidden");
    });
  }

  // Inbox Search input listener
  const inboxSearchInput = byId("inboxSearch");
  if (inboxSearchInput) {
    inboxSearchInput.addEventListener("input", () => {
      renderInbox(state.inboxFiles || []);
    });
  }

  // Dropzone drag highlight effect
  const dropzoneEl = byId("dropzone");
  if (dropzoneEl) {
    ['dragenter', 'dragover'].forEach(eventName => {
      dropzoneEl.addEventListener(eventName, (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropzoneEl.classList.add('drag-active');
      }, false);
    });
    ['dragleave', 'drop'].forEach(eventName => {
      dropzoneEl.addEventListener(eventName, (e) => {
        e.preventDefault();
        e.stopPropagation();
        dropzoneEl.classList.remove('drag-active');
      }, false);
    });
  }

  bootstrap().catch((err) => {
    Toast.error(err.message);
    setStatus(err.message);
  });
  
  // Auto-refresh functionality for real-time updates
  function startAutoRefresh() {
    // Refresh inbox every 3 seconds
    setInterval(async () => {
      try {
        await refreshInbox();
      } catch (err) {
        // Silent refresh errors
      }
    }, 3000);
    
    // Refresh outbox every 5 seconds
    setInterval(async () => {
      try {
        await refreshOutbox();
      } catch (err) {
        // Silent refresh errors
      }
    }, 5000);
  }
  
  // Start auto-refresh after initialization
  setTimeout(() => {
    startAutoRefresh();
  }, 1000);
});

