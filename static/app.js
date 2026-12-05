function getOrCreateWebClientId() {
  try {
    let cid = sessionStorage.getItem("fd_web_client_id");
    if (!cid) {
      cid = `web_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
      sessionStorage.setItem("fd_web_client_id", cid);
    }
    return cid;
  } catch (_) {
    return `web_${Date.now().toString(36)}`;
  }
}

const state = {
  peerIp: "",
  localIp: "",
  tcpPort: 9009,
  localAppPort: 5000,
  localTcpPort: 9009,
  webClientId: getOrCreateWebClientId(),
  isHostDevice: true,
  clientPlatform: "mac",
  clientLabel: "Mac (Host)",
  hostName: "Mac",
  connectedPeerType: null,
  connectedPeerId: "",
  connectedPeerLabel: "",
  detectedClients: [],
  pendingDeliveries: [],
  pendingFileRequests: [],
  _seenDeliveryIds: new Set(),
  _seenRequestIds: new Set(),
  _inboxInitialized: false,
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
  connectionMode: "wifi",
  usbDevices: [],
  selectedUsbSerial: "",
  selectedUsbDevice: null,
  selectedAndroidRemoteFiles: new Set(),
  currentAndroidRemotePath: "/sdcard/Download",
  currentIosRemotePath: "/DCIM",
  remoteBrowserPlatform: "android",
  androidRemoteItems: [],
  tetherFeatureEnabled: true,
  hasBeenTetheredOnce: false,
};


const byId = (id) => document.getElementById(id);

class Toast {
  static create(message, type = "info", duration = 3000) {
    const container = byId("toastContainer");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;

    const trimmedMessage = (message || "").trim();
    // Detect leading emoji / icon if present
    const emojiMatch = trimmedMessage.match(/^(\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*)\s*/u);

    let icon = "";
    let messageText = trimmedMessage;

    if (emojiMatch) {
      icon = emojiMatch[1];
      messageText = trimmedMessage.slice(emojiMatch[0].length);
    } else {
      if (type === "success") icon = "✅";
      else if (type === "error") icon = "❌";
      else if (type === "info") icon = "ℹ️";
      else icon = "💬";
    }

    // Deduplicate toasts: ignore duplicate pop-ups within 3 seconds or existing matching DOM toasts
    const existingToasts = Array.from(container.children);
    const isDuplicate = existingToasts.some((el) => {
      const msgEl = el.querySelector(".toast-message");
      return msgEl && msgEl.textContent.trim() === messageText.trim();
    });

    if (isDuplicate || (Toast._lastMsg === trimmedMessage && Date.now() - (Toast._lastTime || 0) < 3000)) {
      return;
    }
    Toast._lastMsg = trimmedMessage;
    Toast._lastTime = Date.now();

    toast.innerHTML = `
      ${icon ? `<span class="toast-icon">${icon}</span>` : ""}
      <span class="toast-message">${messageText}</span>
    `;

    container.appendChild(toast);

    setTimeout(() => {
      if (toast.parentElement) {
        toast.classList.add("removing");
        setTimeout(() => toast.remove(), 400);
      }
    }, duration);
  }

  static dismissInfo() {
    const container = byId("toastContainer");
    if (!container) return;
    const infoToasts = container.querySelectorAll(".toast.info");
    infoToasts.forEach((t) => {
      t.classList.add("removing");
      setTimeout(() => t.remove(), 250);
    });
  }

  static clear() {
    const container = byId("toastContainer");
    if (container) container.innerHTML = "";
  }

  static success(message, duration) {
    Toast.dismissInfo();
    Toast.create(message, "success", duration);
  }

  static error(message, duration) {
    Toast.dismissInfo();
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
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.floor(Math.log(bytes) / Math.log(1000));
  const p = Math.min(Math.max(i, 0), units.length - 1);
  const val = (bytes / Math.pow(1000, p)).toFixed(2);
  return `${parseFloat(val)} ${units[p]}`;
}

function triggerDownload(url, filename) {
  const a = document.createElement('a');
  a.href = url;
  if (filename) {
    a.download = filename;
  }
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

function saveInboxFileToDownloads(filename, fileId) {
  triggerDownload(`/download/${encodeURIComponent(filename)}`, filename);
  Toast.success(`⬇️ Downloading ${filename}...`);
}

function saveOutboxFileToDownloads(fileId, filename) {
  triggerDownload(`/download-outbox/${encodeURIComponent(fileId)}`, filename);
  Toast.success("⬇️ Starting download...");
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

let _resetTransferTimeout = null;

function cancelPendingTransferStatusReset() {
  if (_resetTransferTimeout) {
    clearTimeout(_resetTransferTimeout);
    _resetTransferTimeout = null;
  }
}

function resetTransferStatusToIdle() {
  if (state.currentOperation) return;

  const bar = byId("bar");
  if (bar) {
    bar.style.width = "0%";
    bar.classList.remove("bar-active");
  }

  const pctText = byId("progressPercent");
  if (pctText) {
    pctText.textContent = "0%";
  }

  const speedBadge = byId("speedBadge");
  if (speedBadge) {
    speedBadge.classList.add("hidden");
    speedBadge.textContent = "⚡ 0 MB/s";
  }

  const transferBadge = byId("transferBadge");
  if (transferBadge) {
    transferBadge.textContent = "Idle";
    transferBadge.className = "status-badge status-idle";
    transferBadge.style.backgroundColor = "";
    transferBadge.style.color = "";
  }

  const etaEl = byId("transferEta");
  if (etaEl) etaEl.textContent = "ETA: --";

  const cancelBtn = byId("cancelTransfer");
  if (cancelBtn) cancelBtn.disabled = true;

  const currentFileNameEl = byId("currentFileName");
  if (currentFileNameEl) currentFileNameEl.textContent = "";

  const currentFileSizeEl = byId("currentFileSize");
  if (currentFileSizeEl) currentFileSizeEl.textContent = "0 B / 0 B (0%)";

  const totalFileSizeEl = byId("totalFileSize");
  if (totalFileSizeEl) totalFileSizeEl.textContent = "0 B";

  const filesCompletedEl = byId("filesCompleted");
  if (filesCompletedEl) filesCompletedEl.textContent = "0 / 0";

  const statusIndicator = document.querySelector(".status-indicator");
  if (statusIndicator) {
    statusIndicator.classList.remove("active");
    statusIndicator.classList.add("idle");
  }

  if (typeof updateSpeedGauge === "function") {
    updateSpeedGauge(0);
  }

  state.lastProgressPercent = 0;
  state.monitoringTransferId = null;
  state.transferId = null;
}

function scheduleTransferStatusReset(delayMs = 2500) {
  cancelPendingTransferStatusReset();
  _resetTransferTimeout = setTimeout(() => {
    resetTransferStatusToIdle();
  }, delayMs);
}

function showTransferProgress() {
  cancelPendingTransferStatusReset();
  const progressContainer = document.querySelector(".progress");
  if (progressContainer) progressContainer.classList.remove("hidden");

  const bar = byId("bar");
  if (bar) {
    bar.style.width = "0%";
    bar.classList.add("bar-active");
  }

  const pctText = byId("progressPercent");
  if (pctText) {
    pctText.textContent = "0%";
    pctText.classList.remove("hidden");
  }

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

function updateProgressDisplay(pct, speedBps, bytesDone, bytesTotal, etaText, filesCompletedText, fileNameText) {
  cancelPendingTransferStatusReset();
  const normPct = Math.min(100, Math.max(0, Math.round(pct)));

  // Ensure progress bar container is visible
  const progressContainer = document.querySelector(".progress");
  if (progressContainer && progressContainer.classList.contains("hidden")) {
    progressContainer.classList.remove("hidden");
  }

  // Update progress bar fill & active state
  const bar = byId("bar");
  if (bar) {
    bar.style.width = `${normPct}%`;
    bar.classList.add("bar-active");
  }

  // Update progress percentage text
  const pctText = byId("progressPercent");
  if (pctText) {
    pctText.textContent = `${normPct}%`;
    pctText.classList.remove("hidden");
  }

  // Update speed badge if available
  const speedBadge = byId("speedBadge");
  if (speedBadge && speedBps > 0) {
    const mbps = (speedBps / (1024 * 1024)).toFixed(1);
    speedBadge.textContent = `⚡ ${mbps} MB/s`;
    speedBadge.classList.remove("hidden");
  }

  // Update filename if provided
  if (fileNameText) {
    const nameEl = byId("currentFileName");
    if (nameEl) nameEl.textContent = fileNameText;
  }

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

  // Auto-reset transfer status and HUD back to 0% after transfer completion
  scheduleTransferStatusReset(2500);
}

function updateMovableCircleColor(progress) {}
function showMovableCircle() {}
function hideMovableCircle() {}

function setTransferProgressText(text) {
  const el = byId("transferProgressText") || byId("currentFileName");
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
  const actionsBox = byId("connectedPeerActions");
  const dirText = byId("activePeerDirectionText");
  const reqBtn = byId("requestFilesFromPeerBtn");
  const quickSendBtn = byId("quickSendToPeerBtn");
  const sendBtn = byId("sendFiles");
  const sendBtnText = sendBtn?.querySelector(".btn-text");
  const sendTargetHint = byId("sendTargetHint");

  const displayLabel = state.connectedPeerLabel || peerIp || "Peer";
  const myLabel = state.isHostDevice ? `${state.hostName || "Mac"}` : (state.clientLabel || "This Device");

  if (isConnected) {
    if (badge) {
      badge.classList.add("connected");
      badge.textContent = `✓ ${displayLabel}`;
    }
    const statusIndicator = document.querySelector(".status-indicator");
    if (statusIndicator) {
      statusIndicator.classList.add("active");
      statusIndicator.classList.remove("idle");
    }
    if (actionsBox) actionsBox.classList.remove("hidden");
    if (dirText) {
      dirText.textContent = `🔗 ${myLabel} ↔ ${displayLabel}`;
    }
    if (reqBtn) {
      if (state.connectedPeerType === "web_peer") {
        reqBtn.classList.remove("hidden");
      } else {
        reqBtn.classList.add("hidden");
      }
    }
    if (quickSendBtn) {
      const qt = quickSendBtn.querySelector(".btn-text");
      if (qt) {
        qt.textContent = state.connectedPeerType === "mac_host"
          ? "📤 Send Files to Mac Inbox"
          : `📤 Send Files to ${displayLabel}`;
      }
    }
    if (sendBtnText) {
      sendBtnText.textContent = state.connectedPeerType === "mac_host"
        ? "⚡ Send Selected Files to Mac"
        : `⚡ Send Selected to ${displayLabel}`;
    }
    if (sendTargetHint) {
      sendTargetHint.textContent = state.connectedPeerType === "mac_host"
        ? `Target: 💻 ${displayLabel} (delivers directly to Mac Received Files)`
        : `Target: ${displayLabel} (Any-to-Any active)`;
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
    if (actionsBox) actionsBox.classList.add("hidden");
    if (reqBtn) reqBtn.classList.add("hidden");
    if (sendBtnText) {
      sendBtnText.textContent = "⚡ Send Selected Files";
    }
    if (sendTargetHint) {
      sendTargetHint.textContent = state.isHostDevice
        ? "Select a connected device in Device Connection or plug in USB to send any-to-any"
        : "Select Mac (Host) or any connected device in Device Connection";
    }
  }
  renderWifiDevices();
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

  const headers = new Headers(options.headers || {});
  if (state?.webClientId && !headers.has("X-FlashDrop-Client-Id")) {
    headers.set("X-FlashDrop-Client-Id", state.webClientId);
  }

  try {
    const response = await fetch(url, { ...options, headers, signal: customSignal });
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

let _lastOutboxClickedIndex = -1;
let _lastInboxClickedIndex = -1;
let _justFinishedDragSelect = false;

function updateOutboxSelectAllButton() {
  const selectAllBtn = byId("selectAllOutbox");
  if (selectAllBtn) {
    selectAllBtn.textContent =
      state.outbox.length && state.selected.size === state.outbox.length
        ? "Clear Selection"
        : "Select All";
  }
}

function updateInboxSelectAllButton() {
  const selectAllBtn = byId("selectAllInbox");
  if (selectAllBtn) {
    const total = (state.inboxFiles || []).length;
    selectAllBtn.textContent =
      total > 0 && state.selectedInbox.size === total
        ? "Clear Selection"
        : "Select All";
  }
}

function renderOutbox() {
  const list = byId("outboxList");
  list.innerHTML = "";
  if (state.outbox.length === 0) {
    list.innerHTML = '<p class="empty-message">No files in outbox</p>';
  }
  state.outbox.forEach((file, index) => {
    const li = document.createElement("li");
    li.dataset.index = index;
    li.dataset.fileId = file.file_id;
    const isSelected = state.selected.has(file.file_id);
    if (isSelected) li.classList.add("selected");

    const fileInfo = document.createElement("div");
    fileInfo.className = "file-info";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = isSelected;
    cb.disabled = file.status === "uploading";
    cb.addEventListener("change", (e) => {
      e.stopPropagation();
      if (cb.checked) {
        state.selected.add(file.file_id);
        li.classList.add("selected");
      } else {
        state.selected.delete(file.file_id);
        li.classList.remove("selected");
      }
      _lastOutboxClickedIndex = index;
      updateOutboxSelectAllButton();
    });

    const badgeInfo = getFileTypeBadge(file.name);
    const badgeSpan = document.createElement("span");
    badgeSpan.className = `file-badge-type ${badgeInfo.class}`;
    badgeSpan.textContent = `${badgeInfo.icon} ${badgeInfo.text}`;

    const link = document.createElement("a");
    link.href = "#";
    link.textContent = `${file.name} (${fmtBytes(file.size)})`;
    link.title = `${file.name} (${fmtBytes(file.size)})`;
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

    // Add click handler to entire list item for selection & Shift+Click range
    li.addEventListener("click", (e) => {
      if (_justFinishedDragSelect) return;
      if (e.target.type !== "checkbox" && e.target.tagName !== "A") {
        if (e.shiftKey && _lastOutboxClickedIndex >= 0) {
          const min = Math.min(_lastOutboxClickedIndex, index);
          const max = Math.max(_lastOutboxClickedIndex, index);
          for (let i = min; i <= max; i++) {
            const f = state.outbox[i];
            if (f) {
              state.selected.add(f.file_id);
              const targetRow = list.querySelector(`li[data-index="${i}"]`);
              if (targetRow) {
                targetRow.classList.add("selected");
                const rowCb = targetRow.querySelector('input[type="checkbox"]');
                if (rowCb) rowCb.checked = true;
              }
            }
          }
        } else {
          cb.checked = !cb.checked;
          if (cb.checked) {
            state.selected.add(file.file_id);
            li.classList.add("selected");
          } else {
            state.selected.delete(file.file_id);
            li.classList.remove("selected");
          }
        }
        _lastOutboxClickedIndex = index;
        updateOutboxSelectAllButton();
      }
    });

    li.appendChild(fileInfo);
    list.appendChild(li);
  });
  updateFileCountBadge();
  updateOutboxSelectAllButton();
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

  files.forEach((file, index) => {
    const li = document.createElement("li");
    li.dataset.index = index;
    li.dataset.fileName = file.name;
    li.dataset.fileId = file.file_id || file.name;
    const isSelected = state.selectedInbox.has(file.name);
    if (isSelected) li.classList.add("selected");

    const fileInfo = document.createElement("div");
    fileInfo.className = "file-info";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = isSelected;
    cb.addEventListener("change", (e) => {
      e.stopPropagation();
      if (cb.checked) {
        state.selectedInbox.add(file.name);
        li.classList.add("selected");
      } else {
        state.selectedInbox.delete(file.name);
        li.classList.remove("selected");
      }
      _lastInboxClickedIndex = index;
      updateInboxSelectAllButton();
    });

    const badgeInfo = getFileTypeBadge(file.name);
    const badgeSpan = document.createElement("span");
    badgeSpan.className = `file-badge-type ${badgeInfo.class}`;
    badgeSpan.textContent = `${badgeInfo.icon} ${badgeInfo.text}`;

    const link = document.createElement("a");
    link.href = "#";
    link.textContent = `${file.name} (${fmtBytes(file.size)})`;
    link.title = `${file.name} (${fmtBytes(file.size)})`;
    link.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      saveInboxFileToDownloads(file.name, file.file_id);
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

    const isDoc = /\.(pdf|txt|md|markdown|py|js|ts|html|css|json|csv|sh|xml|log|yaml|yml|c|cpp|h|java|go|rs|sql|pptx|ppt|docx|doc|xlsx|xls)$/i.test(file.name);
    if (isDoc) {
      const aiBtn = document.createElement("button");
      aiBtn.type = "button";
      aiBtn.className = "btn-ask-ai-inline";
      aiBtn.title = "Ask FlashDrop AI about this file";
      aiBtn.innerHTML = "<span>⚡ Ask AI</span>";
      aiBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        openAiChatForFile(file.file_id || file.name, file.name);
      });
      fileInfo.appendChild(aiBtn);
    }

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

    // Add click handler to entire list item for selection & Shift+Click range
    li.addEventListener("click", (e) => {
      if (_justFinishedDragSelect) return;
      if (
        e.target.type !== "checkbox" &&
        e.target.tagName !== "A" &&
        !e.target.classList.contains("remove-btn") &&
        !e.target.classList.contains("btn-ask-ai-inline") &&
        !e.target.closest(".btn-ask-ai-inline")
      ) {
        if (e.shiftKey && _lastInboxClickedIndex >= 0) {
          const min = Math.min(_lastInboxClickedIndex, index);
          const max = Math.max(_lastInboxClickedIndex, index);
          for (let i = min; i <= max; i++) {
            const f = files[i];
            if (f) {
              state.selectedInbox.add(f.name);
              const targetRow = list.querySelector(`li[data-index="${i}"]`);
              if (targetRow) {
                targetRow.classList.add("selected");
                const rowCb = targetRow.querySelector('input[type="checkbox"]');
                if (rowCb) rowCb.checked = true;
              }
            }
          }
        } else {
          cb.checked = !cb.checked;
          if (cb.checked) {
            state.selectedInbox.add(file.name);
            li.classList.add("selected");
          } else {
            state.selectedInbox.delete(file.name);
            li.classList.remove("selected");
          }
        }
        _lastInboxClickedIndex = index;
        updateInboxSelectAllButton();
      }
    });

    li.appendChild(fileInfo);
    li.appendChild(removeBtn);
    list.appendChild(li);
  });

  updateInboxSelectAllButton();
  updateInboxCountBadge(files.length);
}

// Gallery-style press-and-drag multi-selection (touch on mobile & mouse on desktop)
function setupGalleryDragSelect(listId, listType) {
  const listEl = byId(listId);
  if (!listEl) return;
  const scrollContainer = listEl.closest(".scrollable-list");

  let isPointerDown = false;
  let isDragSelecting = false;
  let startX = 0;
  let startY = 0;
  let startIndex = -1;
  let lastHoveredIndex = -1;
  let initialSet = new Set();

  function getLiFromTarget(target) {
    if (!target) return null;
    if (
      target.tagName === "A" ||
      target.closest("a") ||
      target.closest(".remove-btn") ||
      target.closest(".btn-ask-ai-inline")
    ) {
      return null;
    }
    return target.closest(`#${listId} li[data-index]`);
  }

  function getFileKey(li) {
    return listType === "outbox" ? li.dataset.fileId : li.dataset.fileName;
  }

  function getActiveSet() {
    return listType === "outbox" ? state.selected : state.selectedInbox;
  }

  function applyVisual(li, isSelected) {
    if (!li) return;
    li.classList.toggle("selected", isSelected);
    const cb = li.querySelector('input[type="checkbox"]');
    if (cb) cb.checked = isSelected;
  }

  function updateRange(fromIdx, toIdx) {
    const min = Math.min(fromIdx, toIdx);
    const max = Math.max(fromIdx, toIdx);
    const activeSet = getActiveSet();
    const rows = listEl.querySelectorAll("li[data-index]");

    rows.forEach((row) => {
      const idx = parseInt(row.dataset.index, 10);
      const key = getFileKey(row);
      if (!key) return;

      if (idx >= min && idx <= max) {
        activeSet.add(key);
        applyVisual(row, true);
      } else {
        const wasPreviouslySelected = initialSet.has(key);
        if (wasPreviouslySelected) {
          activeSet.add(key);
          applyVisual(row, true);
        } else {
          activeSet.delete(key);
          applyVisual(row, false);
        }
      }
    });

    if (listType === "outbox") {
      updateOutboxSelectAllButton();
    } else {
      updateInboxSelectAllButton();
    }
  }

  function handleStart(e) {
    const li = getLiFromTarget(e.target);
    if (!li) return;

    isPointerDown = true;
    isDragSelecting = false;
    startX = e.clientX || (e.touches && e.touches[0].clientX) || 0;
    startY = e.clientY || (e.touches && e.touches[0].clientY) || 0;
    startIndex = parseInt(li.dataset.index, 10);
    lastHoveredIndex = startIndex;

    const activeSet = getActiveSet();
    initialSet = new Set(activeSet);
  }

  function handleMove(e) {
    if (!isPointerDown) return;

    const clientX = e.clientX || (e.touches && e.touches[0].clientX) || 0;
    const clientY = e.clientY || (e.touches && e.touches[0].clientY) || 0;

    const deltaX = Math.abs(clientX - startX);
    const deltaY = Math.abs(clientY - startY);

    if (!isDragSelecting && (deltaX > 7 || deltaY > 7)) {
      isDragSelecting = true;
      listEl.classList.add("drag-selecting");
      document.body.classList.add("gallery-drag-selecting");
      updateRange(startIndex, startIndex);
    }

    if (!isDragSelecting) return;

    if (e.cancelable) {
      e.preventDefault();
    }

    // Auto-scroll when dragging near container boundaries
    if (scrollContainer) {
      const rect = scrollContainer.getBoundingClientRect();
      const edge = 35;
      if (clientY > rect.bottom - edge && clientY <= rect.bottom + 30) {
        scrollContainer.scrollTop += 8;
      } else if (clientY < rect.top + edge && clientY >= rect.top - 30) {
        scrollContainer.scrollTop -= 8;
      }
    }

    const underPointer = document.elementFromPoint(clientX, clientY);
    if (!underPointer) return;

    const hoveredLi = underPointer.closest(`#${listId} li[data-index]`);
    if (hoveredLi) {
      const currIdx = parseInt(hoveredLi.dataset.index, 10);
      if (currIdx !== lastHoveredIndex) {
        lastHoveredIndex = currIdx;
        updateRange(startIndex, currIdx);
        if (navigator.vibrate) {
          try { navigator.vibrate(10); } catch (_) {}
        }
      }
    }
  }

  function handleEnd() {
    if (!isPointerDown) return;
    isPointerDown = false;

    if (isDragSelecting) {
      _justFinishedDragSelect = true;
      setTimeout(() => {
        _justFinishedDragSelect = false;
      }, 150);

      listEl.classList.remove("drag-selecting");
      document.body.classList.remove("gallery-drag-selecting");
      isDragSelecting = false;
    }
  }

  // Touch handlers for mobile devices
  listEl.addEventListener("touchstart", handleStart, { passive: true });
  window.addEventListener("touchmove", handleMove, { passive: false });
  window.addEventListener("touchend", handleEnd);
  window.addEventListener("touchcancel", handleEnd);

  // Mouse handlers for desktop
  listEl.addEventListener("mousedown", (e) => {
    if (e.button === 0) handleStart(e);
  });
  window.addEventListener("mousemove", (e) => {
    if (isPointerDown) handleMove(e);
  });
  window.addEventListener("mouseup", (e) => {
    if (isPointerDown) handleEnd();
  });
}

async function refreshOutbox() {
  const data = await fetchJSON("/api/outbox");
  const files = data.files || [];
  state.outbox = files;
  const outboxKey = JSON.stringify(files.map((f) => ({ id: f.file_id, s: f.size, st: f.status })));
  if (state._lastOutboxKey !== outboxKey) {
    state._lastOutboxKey = outboxKey;
    renderOutbox();
  }
}

async function refreshInbox() {
  const data = await fetchJSON("/api/inbox");
  const files = data.files || [];

  const prevCount = state.inboxLength || 0;
  const namesInInbox = new Set(files.map((file) => file.name));
  state.selectedInbox.forEach((name) => {
    if (!namesInInbox.has(name)) {
      state.selectedInbox.delete(name);
    }
  });

  state.inboxFiles = files;
  state.inboxLength = files.length;
  const inboxKey = JSON.stringify(files.map((f) => ({ n: f.name, s: f.size })));
  if (state._lastInboxKey !== inboxKey) {
    state._lastInboxKey = inboxKey;
    renderInbox(state.inboxFiles);
    if (state._inboxInitialized && files.length > prevCount && state.currentOperation !== "receive") {
      Toast.success(`📥 Received ${files.length - prevCount} new file(s) in Inbox!`);
    }
  }
  state._inboxInitialized = true;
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

async function handleGenerateTestFile() {
  const btn = byId("generateTestFileBtn");
  if (btn) setButtonLoading(btn, true);
  try {
    const res = await fetchJSON("/api/generate-test-file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ size_gb: 10, target: "outbox" }),
    });
    if (res && res.ok) {
      Toast.success("🧪 10GB test file added to Outbox! Ready to send or test download.");
      await refreshOutbox();
    } else {
      Toast.error("Failed to generate test file.");
    }
  } catch (e) {
    Toast.error("Error: " + e.message);
  } finally {
    if (btn) setButtonLoading(btn, false);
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

function openShortcutsModal() {
  const modal = byId("shortcutsModal");
  if (modal) modal.classList.remove("hidden");
}

function closeShortcutsModal() {
  const modal = byId("shortcutsModal");
  if (modal) modal.classList.add("hidden");
}

function toggleShortcutsModal() {
  const modal = byId("shortcutsModal");
  if (!modal) return;
  if (modal.classList.contains("hidden")) {
    openShortcutsModal();
  } else {
    closeShortcutsModal();
  }
}

function isInputFocused() {
  const active = document.activeElement;
  if (!active) return false;
  const tag = active.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || active.isContentEditable;
}

function handleGlobalShortcuts(e) {
  const inputActive = isInputFocused();

  // Escape key always closes open modals or deselects files
  if (e.key === "Escape") {
    const shortcutsModal = byId("shortcutsModal");
    const qrModal = byId("qrModal");
    const downloadModal = byId("downloadModal");
    const androidFilesModal = byId("androidFilesModal");

    if (shortcutsModal && !shortcutsModal.classList.contains("hidden")) {
      closeShortcutsModal();
      e.preventDefault();
      return;
    }
    if (qrModal && !qrModal.classList.contains("hidden")) {
      qrModal.classList.add("hidden");
      e.preventDefault();
      return;
    }
    if (downloadModal && !downloadModal.classList.contains("hidden")) {
      closeDownloadModal();
      e.preventDefault();
      return;
    }
    if (androidFilesModal && !androidFilesModal.classList.contains("hidden")) {
      closeAndroidFilesModal();
      e.preventDefault();
      return;
    }
    if (inputActive) {
      document.activeElement.blur();
      e.preventDefault();
      return;
    }

    // Deselect files if no modal is open
    if (state.selected.size > 0 || state.selectedInbox.size > 0) {
      state.selected.clear();
      state.selectedInbox.clear();
      renderOutbox();
      renderInbox(state.inboxFiles || []);
      const selectAllOutboxBtn = byId("selectAllOutbox");
      if (selectAllOutboxBtn) selectAllOutboxBtn.textContent = "Select All";
      const selectAllInboxBtn = byId("selectAllInbox");
      if (selectAllInboxBtn) selectAllInboxBtn.textContent = "Select All";
      Toast.info("Cleared file selections");
      e.preventDefault();
      return;
    }
  }

  // Cmd+Enter or Ctrl+Enter triggers send files
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
    e.preventDefault();
    const sendBtn = byId("sendFiles");
    if (sendBtn && !sendBtn.disabled) {
      sendBtn.click();
    }
    return;
  }

  // If typing inside an input/textarea, do NOT intercept regular keys
  if (inputActive) return;

  // Don't intercept if modifier keys like Alt or Ctrl/Meta are held (except handled above)
  if (e.altKey || e.metaKey || e.ctrlKey) return;

  const key = e.key;

  // ? or Shift + / -> Toggle shortcuts modal
  if (key === "?" || (key === "/" && e.shiftKey)) {
    e.preventDefault();
    toggleShortcutsModal();
    return;
  }

  // 1 -> Switch to Wi-Fi mode
  if (key === "1") {
    e.preventDefault();
    switchConnectionMode("wifi");
    Toast.info("📶 Mode: Wi-Fi / Hotspot");
    return;
  }

  // 2 -> Switch to USB Cable mode
  if (key === "2") {
    e.preventDefault();
    switchConnectionMode("usb");
    Toast.info("🔌 Mode: USB Cable");
    return;
  }

  // Q or q -> Toggle QR code modal
  if (key === "q" || key === "Q") {
    e.preventDefault();
    const qrModal = byId("qrModal");
    if (qrModal && !qrModal.classList.contains("hidden")) {
      qrModal.classList.add("hidden");
    } else {
      byId("openQrBtn")?.click();
    }
    return;
  }

  // T or t -> Toggle night shift / dark theme
  if (key === "t" || key === "T") {
    e.preventDefault();
    byId("themeToggle")?.click();
    return;
  }

  // U or O -> Browse files to send
  if (key === "u" || key === "U" || key === "o" || key === "O") {
    e.preventDefault();
    byId("fileInput")?.click();
    return;
  }

  // Enter -> Send selected files
  if (key === "Enter") {
    const sendBtn = byId("sendFiles");
    if (sendBtn && !sendBtn.disabled) {
      e.preventDefault();
      sendBtn.click();
      return;
    }
  }

  // A or a -> Select all files (in outbox or Android files modal)
  if (key === "a" || key === "A") {
    e.preventDefault();
    const androidFilesModal = byId("androidFilesModal");
    if (androidFilesModal && !androidFilesModal.classList.contains("hidden")) {
      byId("androidSelectAllBtn")?.click();
    } else {
      byId("selectAllOutbox")?.click();
    }
    return;
  }

  // R or r -> Refresh all queues & USB devices
  if (key === "r" || key === "R") {
    e.preventDefault();
    refreshOutbox().catch(() => {});
    refreshInbox().catch(() => {});
    if (state.connectionMode === "usb") {
      scanUsbDevices(true);
    }
    Toast.info("🔄 Refreshed files & devices");
    return;
  }

  // D or d -> Download / save selected files
  if (key === "d" || key === "D") {
    e.preventDefault();
    if (state.selectedInbox.size > 0) {
      byId("downloadSelectedInbox")?.click();
    } else if (state.selected.size > 0) {
      byId("downloadSelectedOutbox")?.click();
    } else {
      Toast.info("Select files in Inbox or Outbox to download");
    }
    return;
  }

  // / -> Quick search received files
  if (key === "/") {
    e.preventDefault();
    const searchInput = byId("inboxSearch");
    if (searchInput) {
      searchInput.focus();
      searchInput.select();
    }
    return;
  }

  // P or p -> Push selected files to connected USB phone (Android or iPhone)
  if (key === "p" || key === "P") {
    e.preventDefault();
    const isIos = state.selectedUsbDevice?.platform === "ios";
    const pushBtn = byId(isIos ? "sendToIosUsbBtn" : "sendToAndroidUsbBtn");
    if (pushBtn && !pushBtn.disabled) {
      pushBtn.click();
    } else {
      switchConnectionMode("usb");
      Toast.info("Switched to USB mode to push files to phone");
    }
    return;
  }

  // B or b -> Browse connected USB phone storage (Android or iPhone)
  if (key === "b" || key === "B") {
    e.preventDefault();
    const isIos = state.selectedUsbDevice?.platform === "ios";
    const browseBtn = byId(isIos ? "openIosFilesBtn" : "openAndroidFilesBtn");
    if (browseBtn) {
      browseBtn.click();
    } else {
      switchConnectionMode("usb");
    }
    return;
  }

  // I or i -> Share selected files to iPhone
  if (key === "i" || key === "I") {
    e.preventDefault();
    const iosBtn = byId("sendToIosUsbBtn");
    if (iosBtn && !iosBtn.disabled) {
      iosBtn.click();
    } else {
      switchConnectionMode("usb");
      Toast.info("Switched to USB mode for iPhone sharing");
    }
    return;
  }

  // S or s -> Rescan USB devices
  if (key === "s" || key === "S") {
    e.preventDefault();
    if (state.connectionMode === "usb") {
      scanUsbDevices(true);
    } else {
      switchConnectionMode("usb");
    }
    return;
  }

  // Delete or Backspace -> Delete selected files
  if (key === "Delete" || key === "Backspace") {
    if (state.selectedInbox.size > 0) {
      e.preventDefault();
      byId("deleteSelectedInbox")?.click();
    } else if (state.selected.size > 0) {
      e.preventDefault();
      byId("deleteSelectedOutbox")?.click();
    }
    return;
  }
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
      state.selectedInbox.clear();
      renderInbox(state.inboxFiles);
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

  cancelPendingTransferStatusReset();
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

async function uploadBatchFiles(fileBatch, batchIndex, totalBatches, overallCompletedCount, totalFiles, overallTotalBytes, overallUploadedBytesRef, uploadUrl = "/api/upload") {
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
        const batchDoneCount = event.loaded >= event.total ? fileBatch.length : Math.floor((event.loaded / Math.max(event.total, 1)) * fileBatch.length);
        const currentDoneCount = overallCompletedCount + batchDoneCount;
        const filesText = `${currentDoneCount} / ${totalFiles}`;
        const activeFileName = fileBatch.length === 1 ? fileBatch[0].name : `Uploading ${currentDoneCount}/${totalFiles} file(s)`;
        
        updateProgressDisplay(pct, speed, currentOverallBytes, overallTotalBytes, etaText, filesText, activeFileName);
        setTransferProgressText(activeFileName);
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

    xhr.open("POST", uploadUrl, true);
    if (state?.webClientId) {
      xhr.setRequestHeader("X-FlashDrop-Client-Id", state.webClientId);
    }
    xhr.send(form);
  });
}

function clearUploadingPlaceholders() {
  state.outbox = state.outbox.filter((item) => item.status !== "uploading");
  renderOutbox();
}

function applyPeerConnection(res, fallbackIp = "") {
  state.peerIp = res.peer_ip || fallbackIp;
  state.peerAppPort = res.peer ? res.peer.app_port : 5000;
  state.peerTcpPort = res.peer ? res.peer.tcp_port : 9009;
  state.connectedPeerType = res.peer_type || (res.tcp_connected ? "tcp_peer" : "web_peer");
  state.connectedPeerId = res.client_id || "";
  state.connectedPeerLabel = res.peer_label || state.peerIp;
  updateConnectionStatus(true, state.peerIp);
}

function disconnectPeer() {
  state.peerIp = "";
  state.connectedPeerType = null;
  state.connectedPeerId = "";
  state.connectedPeerLabel = "";
  updateConnectionStatus(false);
  Toast.info("🔌 Disconnected from peer");
}

async function connectToDeviceTarget(target) {
  const payload = {
    peer_type: target.peerType || "",
    ip: target.ip || "",
    peer_ip: target.ip || "",
    client_id: target.clientId || "",
  };
  try {
    const res = await fetchJSON("/api/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      if (target.label && !res.peer_label) res.peer_label = target.label;
      applyPeerConnection(res, target.ip);
      const ipInput = byId("peerIp");
      if (ipInput && res.peer_ip) ipInput.value = res.peer_ip;
      Toast.success(`✓ Connected to ${state.connectedPeerLabel}`);
    } else {
      Toast.error(res.error || "Could not connect to device");
    }
  } catch (err) {
    Toast.error(`Connection failed: ${err.message}`);
  }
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
      applyPeerConnection(res, cleanIp);
      Toast.success(`Connected to ${state.connectedPeerLabel}`);
    } else {
      disconnectPeer();
      Toast.error(`Connection failed: ${res.error || "Peer unreachable"}`);
    }
  } catch (err) {
    state.peerIp = "";
    state.connectedPeerType = null;
    state.connectedPeerId = "";
    state.connectedPeerLabel = "";
    updateConnectionStatus(false);
    Toast.error(`Connection failed: ${err.message}`);
  } finally {
    setButtonLoading(connectBtn, false);
  }
}

async function deliverOutboxItemsToPeer(selectedItems) {
  const totalFiles = selectedItems.length;
  const totalBytes = selectedItems.reduce((sum, item) => sum + (item.size || 0), 0);

  cancelPendingTransferStatusReset();
  state.currentOperation = "send";
  state.transferStartTime = Date.now();
  state.cancelRequested = false;
  state.transferTotalSize = totalBytes;

  const statusIndicator = document.querySelector(".status-indicator");
  if (statusIndicator) {
    statusIndicator.classList.remove("idle");
    statusIndicator.classList.add("active");
  }

  const sendBtn = byId("sendFiles");
  setButtonLoading(sendBtn, true);
  updateRunningStatus(true);

  try {
    if (state.connectedPeerType === "mac_host") {
      const res = await fetchJSON("/api/transfer-to-inbox", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file_ids: selectedItems.map((i) => i.file_id) }),
      });
      if (!res.ok) throw new Error(res.error || "Transfer to Mac Inbox failed");
      state.selected.clear();
      renderOutbox();
      await refreshInbox().catch(() => {});
      playSuccessChime();
      markTransferCompleted(totalBytes, totalFiles, `Sent ${totalFiles} file(s) to Mac Inbox (${fmtBytes(totalBytes)})`);
      Toast.success(`🎉 Sent ${totalFiles} file(s) directly to Mac Received Files!`);
      return true;
    }

    if (state.connectedPeerType === "web_peer") {
      const myLabel = state.isHostDevice ? `${state.hostName || "Mac"} (Mac Host)` : (state.clientLabel || "Peer");
      const res = await fetchJSON("/api/peer/send-to-client", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_client_id: state.connectedPeerId,
          target_ip: state.peerIp,
          file_ids: selectedItems.map((i) => i.file_id),
          sender_label: myLabel,
        }),
      });
      if (!res.ok) throw new Error(res.error || "Send to connected device failed");
      state.selected.clear();
      renderOutbox();
      playSuccessChime();
      markTransferCompleted(totalBytes, totalFiles, `Sent ${totalFiles} file(s) to ${state.connectedPeerLabel}`);
      Toast.success(`📤 Sent ${totalFiles} file(s) to ${state.connectedPeerLabel}!`);
      return true;
    }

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
      return false;
    }

    state.transferId = res.transfer_id;
    state.monitoringTransferId = null;

    Toast.info("📤 Transfer started");
    state.selected.clear();
    renderOutbox();
    monitorTransfer();
    return true;
  } catch (err) {
    Toast.error(`Send failed: ${err.message}`);
    updateRunningStatus(false);
    return false;
  } finally {
    if (state.connectedPeerType === "mac_host" || state.connectedPeerType === "web_peer") {
      state.currentOperation = null;
      updateRunningStatus(false);
    }
    setButtonLoading(sendBtn, false);
  }
}

async function sendFilesDirectlyFromDevice(files) {
  if (!files || !files.length) return;
  if (!state.peerIp && !state.connectedPeerType) {
    Toast.error("Select a target device in Device Connection first.");
    return;
  }

  const fileArray = Array.from(files);
  const totalFiles = fileArray.length;
  const totalBytes = fileArray.reduce((sum, f) => sum + f.size, 0);

  cancelPendingTransferStatusReset();
  state.currentOperation = "upload";
  state.uploadXhr = null;
  state.lastProgressPercent = 0;
  state.transferTotalSize = totalBytes;
  state.transferStartTime = Date.now();

  const transferDetails = byId("transferDetails");
  if (transferDetails) transferDetails.style.display = "block";
  const totalFileSize = byId("totalFileSize");
  if (totalFileSize) totalFileSize.textContent = fmtBytes(totalBytes);
  const filesCompleted = byId("filesCompleted");
  if (filesCompleted) filesCompleted.textContent = `0 / ${totalFiles}`;
  setCurrentFileDetails(`0 / ${totalFiles} files`, fmtBytes(totalBytes));

  const transferBadge = byId("transferBadge");
  if (transferBadge) {
    transferBadge.textContent = "Sending";
    transferBadge.className = "status-badge status-sending";
  }
  updateRunningStatus(true);
  const cancelBtn = byId("cancelTransfer");
  if (cancelBtn) cancelBtn.disabled = false;
  showTransferProgress();

  const directToInbox = state.connectedPeerType === "mac_host";
  const uploadUrl = directToInbox ? "/api/upload-to-inbox" : "/api/upload";
  const targetName = state.connectedPeerLabel || state.peerIp || "Device";
  Toast.info(`📤 Sending ${totalFiles} file(s) to ${targetName}...`);

  const BATCH_SIZE = 20;
  const batches = [];
  for (let i = 0; i < totalFiles; i += BATCH_SIZE) {
    batches.push(fileArray.slice(i, i + BATCH_SIZE));
  }

  let completedCount = 0;
  const overallUploadedBytes = { value: 0 };
  const uploadedRecords = [];

  for (let bIndex = 0; bIndex < batches.length; bIndex++) {
    const currentBatch = batches[bIndex];
    try {
      const batchFiles = await uploadBatchFiles(
        currentBatch,
        bIndex + 1,
        batches.length,
        completedCount,
        totalFiles,
        totalBytes,
        overallUploadedBytes,
        uploadUrl,
      );
      completedCount += currentBatch.length;
      if (filesCompleted) filesCompleted.textContent = `${completedCount} / ${totalFiles}`;
      if (Array.isArray(batchFiles)) uploadedRecords.push(...batchFiles);
    } catch (err) {
      state.currentOperation = null;
      state.uploadXhr = null;
      updateRunningStatus(false);
      if (cancelBtn) cancelBtn.disabled = true;
      Toast.error(`Send failed: ${err.message}`);
      return;
    }
  }

  state.currentOperation = null;
  state.uploadXhr = null;
  if (cancelBtn) cancelBtn.disabled = true;

  if (directToInbox) {
    updateRunningStatus(false);
    await refreshInbox().catch(() => {});
    playSuccessChime();
    markTransferCompleted(totalBytes, totalFiles, `Sent ${totalFiles} file(s) to Mac Inbox (${fmtBytes(totalBytes)})`);
    Toast.success(`🎉 Sent ${totalFiles} file(s) directly to Mac Received Files!`);
    return;
  }

  // Upload finished to Outbox -> deliver straight to connected web_peer / tcp_peer
  await refreshOutbox().catch(() => {});
  if (uploadedRecords.length > 0) {
    await deliverOutboxItemsToPeer(uploadedRecords);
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

  // If in USB mode or if a USB device is selected and no Wi-Fi peer is connected, route directly to USB
  if (state.connectionMode === "usb" || (!state.peerIp && !state.connectedPeerType && state.selectedUsbDevice)) {
    if (!state.selectedUsbDevice) {
      Toast.error("No USB device selected. Please select a connected mobile device.");
      return;
    }
    if (selectedItems.length === 0) {
      Toast.error("Select at least one file from Outbox to send.");
      return;
    }
    if (state.selectedUsbDevice.platform === "android") {
      return await sendSelectedToAndroid();
    } else {
      return await sendSelectedToIos();
    }
  }

  if (!state.peerIp && !state.connectedPeerType) {
    Toast.error("Connect to a peer or Mac in Device Connection first.");
    return;
  }

  if (selectedItems.length === 0) {
    Toast.error("Select at least one file from Outbox to send.");
    return;
  }

  return await deliverOutboxItemsToPeer(selectedItems);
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
        if (t.status === "completed") {
          scheduleTransferStatusReset(2500);
        } else {
          scheduleTransferStatusReset(1500);
        }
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

function getPlatformIcon(platform) {
  if (platform === "iphone" || platform === "ipad" || platform === "ios") return "🍏";
  if (platform === "android") return "🤖";
  if (platform === "mac" || platform === "mac_host") return "💻";
  if (platform === "windows") return "🪟";
  return "🌐";
}

function updateDeviceRoleBanner() {
  const iconEl = byId("deviceRoleIcon");
  const textEl = byId("deviceRoleText");
  if (!iconEl || !textEl) return;

  if (state.isHostDevice) {
    iconEl.textContent = "💻";
    textEl.textContent = `Host: ${state.hostName || "Mac"} (${state.localIp || "localhost"}) · Any connected device can send & receive`;
  } else {
    iconEl.textContent = getPlatformIcon(state.clientPlatform);
    textEl.textContent = `You are on ${state.clientLabel || "Remote Device"} · Send directly to Mac or any peer`;
  }
}

function renderWifiDevices() {
  const container = byId("wifiDevicesContainer");
  if (!container) return;

  const targets = [];
  if (!state.isHostDevice && state.localIp) {
    targets.push({
      peerType: "mac_host",
      clientId: "mac_host",
      ip: state.localIp,
      platform: "mac_host",
      label: `${state.hostName || "Mac"} (Host Inbox)`,
      subtitle: `Direct Mac Inbox · ${state.localIp}`,
    });
  }

  (state.detectedClients || []).forEach((c) => {
    targets.push({
      peerType: "web_peer",
      clientId: c.client_id || "",
      ip: c.ip || "",
      platform: c.platform || "browser",
      label: c.label || "Device",
      subtitle: `${(c.platform || "browser").toUpperCase()} · ${c.ip}`,
    });
  });

  if (targets.length === 0) {
    const qrUrl = state.localIp ? `http://${state.localIp}:${state.localAppPort || 5000}` : "this Mac's URL";
    container.innerHTML = `
      <div class="usb-empty-state" style="padding: 14px 12px;">
        <div class="usb-empty-icon" style="font-size: 1.5rem;">📱 ↔ 💻</div>
        <h4 style="margin: 4px 0; font-size: 0.88rem;">No Browser / Mobile Peers Active Yet</h4>
        <p style="font-size: 0.76rem; color: var(--text-muted); margin: 0;">
          Open <code>${escapeHtml(qrUrl)}</code> or scan the QR Code on your iPhone, iPad, Android, or another computer to send files any-to-any.
        </p>
      </div>
    `;
    return;
  }

  container.innerHTML = targets
    .map((t, idx) => {
      const isSelected =
        (t.peerType === "mac_host" && state.connectedPeerType === "mac_host") ||
        (t.peerType === "web_peer" &&
          state.connectedPeerType === "web_peer" &&
          ((t.clientId && t.clientId === state.connectedPeerId) || t.ip === state.peerIp));
      const statusBadge = isSelected ? "Connected" : "Ready";
      const statusClass = isSelected ? "status-connected" : "status-idle";
      return `
        <div class="usb-device-card wifi-peer-card ${isSelected ? "selected" : ""}" data-idx="${idx}">
          <div class="usb-device-info">
            <span class="usb-device-icon">${getPlatformIcon(t.platform)}</span>
            <div class="usb-device-meta">
              <h4>${escapeHtml(t.label)}</h4>
              <span>${escapeHtml(t.subtitle)}</span>
            </div>
          </div>
          <span class="status-badge ${statusClass}">${statusBadge}</span>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".wifi-peer-card").forEach((card) => {
    card.addEventListener("click", () => {
      const idx = parseInt(card.getAttribute("data-idx"), 10);
      const target = targets[idx];
      if (target) connectToDeviceTarget(target);
    });
  });
}

async function checkDetectedClients(isManual = false) {
  const scanBtn = byId("scanWifiDevicesBtn");
  if (isManual && scanBtn) setButtonLoading(scanBtn, true);
  try {
    const data = await fetchJSON(`/api/network/detected-clients?client_id=${encodeURIComponent(state.webClientId)}`, {}, 5000);
    if (data && data.ok) {
      if (data.mac_ip) state.localIp = data.mac_ip;
      if (data.host_name) state.hostName = data.host_name;
      if (typeof data.is_host_device === "boolean") state.isHostDevice = data.is_host_device;
      state.detectedClients = data.clients || [];
      updateDeviceRoleBanner();
      renderWifiDevices();
      if (isManual) {
        const count = state.detectedClients.length + (state.isHostDevice ? 0 : 1);
        Toast.info(count > 0 ? `📶 Found ${count} available peer(s)` : "📶 No other browser peers detected yet");
      }
    }
  } catch (err) {
    if (isManual) Toast.error(`Scan failed: ${err.message}`);
  } finally {
    if (isManual && scanBtn) setButtonLoading(scanBtn, false);
  }
}

function renderIncomingDeliveries(deliveries) {
  state.pendingDeliveries = deliveries || [];
  const banner = byId("incomingWebTransferBanner");
  const listEl = byId("incomingWebFilesList");
  const titleEl = byId("incomingPeerTitle");
  const subEl = byId("incomingPeerSubtitle");
  if (!banner || !listEl) return;

  if (!state.pendingDeliveries.length) {
    banner.classList.add("hidden");
    listEl.innerHTML = "";
    return;
  }

  const latest = state.pendingDeliveries[state.pendingDeliveries.length - 1];
  if (titleEl) titleEl.textContent = `Incoming from ${latest.sender_label || "Peer"}`;

  const allFiles = [];
  state.pendingDeliveries.forEach((dlv) => {
    (dlv.files || []).forEach((f) => {
      allFiles.push({ ...f, delivery_id: dlv.delivery_id, sender_label: dlv.sender_label });
    });
  });

  if (subEl) subEl.textContent = `${allFiles.length} file(s) ready to save to this device`;

  listEl.innerHTML = allFiles
    .map((f) => `
      <li>
        <div class="file-info">
          <span class="file-badge-type badge-default">📄 FILE</span>
          <span style="font-weight: 600;">${escapeHtml(f.name)} (${fmtBytes(f.size)})</span>
        </div>
        <button type="button" class="btn btn-primary btn-xs incoming-save-one-btn" data-url="${escapeHtml(f.download_url)}" data-name="${escapeHtml(f.name)}">
          📥 Save
        </button>
      </li>
    `)
    .join("");

  listEl.querySelectorAll(".incoming-save-one-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const url = btn.getAttribute("data-url");
      const fname = btn.getAttribute("data-name");
      if (url) triggerDownload(url, fname);
    });
  });

  banner.classList.remove("hidden");

  let hasNew = false;
  state.pendingDeliveries.forEach((d) => {
    if (!state._seenDeliveryIds.has(d.delivery_id)) {
      state._seenDeliveryIds.add(d.delivery_id);
      hasNew = true;
    }
  });
  if (hasNew) {
    playSuccessChime();
    Toast.success(`📥 Incoming ${allFiles.length} file(s) from ${latest.sender_label || "Peer"}!`);
  }
}

function renderFileRequests(reqs) {
  state.pendingFileRequests = reqs || [];
  const banner = byId("fileRequestBanner");
  const titleEl = byId("fileRequestTitle");
  const subEl = byId("fileRequestSubtitle");
  if (!banner) return;

  if (!state.pendingFileRequests.length) {
    banner.classList.add("hidden");
    return;
  }

  const latest = state.pendingFileRequests[state.pendingFileRequests.length - 1];
  if (titleEl) titleEl.textContent = `${latest.requester_label || "Mac"} is requesting files`;
  if (subEl) subEl.textContent = "Tap 'Choose & Send Files' to pick photos, videos, or files on this device";
  banner.classList.remove("hidden");

  if (!state._seenRequestIds.has(latest.request_id)) {
    state._seenRequestIds.add(latest.request_id);
    Toast.info(`📲 ${latest.requester_label || "Mac"} requested files from this device`);
  }
}

async function sendWebPeerHeartbeat() {
  try {
    const res = await fetchJSON("/api/network/heartbeat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        client_id: state.webClientId,
        platform: state.clientPlatform,
        label: state.clientLabel,
      }),
    }, 4000);
    if (res && res.ok) {
      renderIncomingDeliveries(res.incoming || []);
      renderFileRequests(res.file_requests || []);
    }
  } catch (_) {
    // Ignore transient heartbeat errors
  }
}

async function bootstrap() {
  // Immediately scan USB devices and tether status on startup without waiting for network
  scanUsbDevices(false).catch(() => {});
  refreshTetheringAndDevices(false).catch(() => {});

  try {
    const data = await fetchJSON("/api/local-info", {}, 3000);
    if (data && data.ip) {
      state.localIp = data.ip;
      state.localAppPort = data.app_port;
      state.localTcpPort = data.tcp_port;
      state.hostName = data.host_name || "Mac";
      state.isHostDevice = data.is_host_device !== undefined ? Boolean(data.is_host_device) : true;
      state.clientPlatform = data.client_platform || (state.isHostDevice ? "mac" : "browser");
      state.clientLabel = data.client_label || (state.isHostDevice ? `${state.hostName} (Mac Host)` : "Browser Device");

      const isOffline = Boolean(data.is_offline || data.ip === "127.0.0.1");
      const hostUrl = `http://${data.ip}:${data.app_port}`;
      const localUrlEl = byId("localUrl");
      if (localUrlEl) {
        localUrlEl.textContent = isOffline ? `${hostUrl} (USB Mode)` : hostUrl;
        localUrlEl.title = isOffline ? "Wi-Fi is off. Operating locally for USB transfers & bridge." : "Local Wi-Fi Network Address";
      }

      const localAppPortEl = byId("localAppPort");
      const localTcpPortEl = byId("localTcpPort");
      if (localAppPortEl) localAppPortEl.textContent = data.app_port;
      if (localTcpPortEl) localTcpPortEl.textContent = data.tcp_port;

      const urlListDiv = byId("urlList");
      if (urlListDiv) {
        urlListDiv.innerHTML = "";
        const urlItem = document.createElement("div");
        urlItem.className = "url-item";
        urlItem.innerHTML = `
          <code>http://${data.ip}:${data.app_port}</code>
          <button class="copy-btn btn-sm" title="Copy IP" onclick="window.copyToClipboard('${data.ip}', '📋 IP Address Copied to Clipboard')">📋 Copy IP</button>
        `;
        urlListDiv.appendChild(urlItem);
      }

      updateDeviceRoleBanner();
      // Auto-connect remote devices (like iPhone Safari) to Host Mac so iPhone -> Mac works immediately
      if (!state.isHostDevice && !state.peerIp) {
        state.peerIp = data.ip;
        state.connectedPeerType = "mac_host";
        state.connectedPeerId = "mac_host";
        state.connectedPeerLabel = `${state.hostName} (Mac Host)`;
        updateConnectionStatus(true, data.ip);
      }
    }
  } catch (err) {
    console.debug("Local network info not available offline:", err);
  }

  checkDetectedClients(false).catch(() => {});
  sendWebPeerHeartbeat().catch(() => {});

  try { await refreshOutbox(); } catch (_) {}
  try { await refreshInbox(); } catch (_) {}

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

// =============================================================================
// USB CABLE TRANSFER & DEVICE MANAGEMENT (ANDROID & IPHONE)
// =============================================================================

function switchConnectionMode(mode) {
  state.connectionMode = mode;
  const wifiTab = byId("modeTabWifi");
  const usbTab = byId("modeTabUsb");
  const wifiPanel = byId("wifiModePanel");
  const usbPanel = byId("usbModePanel");

  if (mode === "usb") {
    wifiTab?.classList.remove("active");
    usbTab?.classList.add("active");
    wifiPanel?.classList.add("hidden");
    usbPanel?.classList.remove("hidden");
    scanUsbDevices(true);
  } else {
    usbTab?.classList.remove("active");
    wifiTab?.classList.add("active");
    usbPanel?.classList.add("hidden");
    wifiPanel?.classList.remove("hidden");
    updateConnectionStatus(Boolean(state.peerIp), state.peerIp);
  }
}

async function scanUsbDevices(isManual = false) {
  const scanBtn = byId("scanUsbDevicesBtn");
  const scanNowBtn = byId("scanUsbNowBtn");
  if (isManual) {
    if (scanBtn) setButtonLoading(scanBtn, true);
    if (scanNowBtn) setButtonLoading(scanNowBtn, true);
  }

  try {
    const data = await fetchJSON("/api/usb/devices", {}, 8000);
    const devices = data.all_devices || [];
    state.usbDevices = devices;
    renderUsbDevices(data, isManual);

    if (isManual) {
      if (devices.length > 0) {
        Toast.success(`🔌 Found ${devices.length} USB mobile device(s)!`);
      } else {
        Toast.info("ℹ️ No USB mobile device found. Please check cable & USB debugging.");
      }
    }
  } catch (err) {
    if (isManual) {
      Toast.error(`USB scan failed: ${err.message}`);
    }
  } finally {
    if (isManual) {
      if (scanBtn) setButtonLoading(scanBtn, false);
      if (scanNowBtn) setButtonLoading(scanNowBtn, false);
    }
  }
}

function renderUsbDevices(data, forceRender = false, skipTetherSync = false) {
  const container = byId("usbDevicesContainer");
  const actionsArea = byId("usbActionsArea");
  const selectEl = byId("usbDeviceSelect");
  const devices = data.all_devices || [];

  if (!container || !actionsArea || !selectEl) return;

  // Synchronize Tethering Card counts & platform detection
  const androidCount = devices.filter((d) => d.platform === "android").length;
  const iosCount = devices.filter((d) => d.platform === "ios").length;
  const androidBadge = byId("androidCountBadge");
  const iosBadge = byId("iosCountBadge");
  if (androidBadge && androidBadge.textContent !== String(androidCount)) {
    androidBadge.textContent = String(androidCount);
  }
  if (iosBadge && iosBadge.textContent !== String(iosCount)) {
    iosBadge.textContent = String(iosCount);
  }

  // Prevent DOM thrashing / jumping if devices have not changed
  const devKey = JSON.stringify(devices.map((d) => ({ s: d.serial, st: d.state, m: d.model, n: d.name })));
  if (!forceRender && state._lastRenderedDevicesKey === devKey) {
    return;
  }
  state._lastRenderedDevicesKey = devKey;

  if (devices.length === 0) {
    container.innerHTML = `
      <div id="usbEmptyState" class="usb-empty-state">
        <div class="usb-empty-icon">🔌</div>
        <h4 style="margin: 6px 0 4px; font-size: 0.95rem;">No USB Mobile Device Detected</h4>
        <p style="font-size: 0.8rem; color: var(--text-muted); margin-bottom: 10px;">
          Plug in your Android or iPhone with a USB cable to begin.
        </p>
        <button id="scanUsbNowBtn" class="btn btn-primary btn-sm" type="button">🔍 Detect Connected Devices</button>
      </div>
    `;
    const btn = byId("scanUsbNowBtn");
    if (btn) btn.addEventListener("click", () => scanUsbDevices(true));

    actionsArea.classList.add("hidden");
    state.selectedUsbSerial = "";
    state.selectedUsbDevice = null;
    updateTetherDeviceDisplay();

    if (state.connectionMode === "usb") {
      const badge = byId("connectionStatus");
      if (badge) {
        badge.classList.remove("connected");
        badge.textContent = "USB: No Device";
      }
    }
    return;
  }

  // Populate Device Cards
  container.innerHTML = devices
    .map((dev) => {
      const isAndroid = dev.platform === "android";
      const icon = isAndroid ? "🤖" : "🍏";
      const isSelected = dev.serial === state.selectedUsbSerial || (!state.selectedUsbSerial && dev === devices[0]);
      const statusClass = dev.state === "ready" ? "status-connected" : "status-disconnected";
      return `
        <div class="usb-device-card ${isSelected ? 'selected' : ''}" data-serial="${dev.serial}">
          <div class="usb-device-info">
            <span class="usb-device-icon">${icon}</span>
            <div class="usb-device-meta">
              <h4>${dev.name || dev.model}</h4>
              <span>${dev.platform.toUpperCase()} · ${dev.status_text || dev.state} · ${dev.serial}</span>
            </div>
          </div>
          <span class="status-badge ${statusClass}">${dev.state === "ready" ? "Ready" : dev.state}</span>
        </div>
      `;
    })
    .join("");

  // Add click listener to cards
  container.querySelectorAll(".usb-device-card").forEach((card) => {
    card.addEventListener("click", () => {
      const serial = card.getAttribute("data-serial");
      selectUsbDevice(serial);
    });
  });

  // Populate Select Dropdown
  selectEl.innerHTML = devices
    .map((dev) => {
      const icon = dev.platform === "android" ? "🤖 Android:" : "🍏 iPhone:";
      return `<option value="${dev.serial}">${icon} ${dev.name || dev.model} (${dev.serial})</option>`;
    })
    .join("");

  actionsArea.classList.remove("hidden");

  // Default selection if not already selected
  const targetSerial = state.selectedUsbSerial && devices.some((d) => d.serial === state.selectedUsbSerial)
    ? state.selectedUsbSerial
    : devices[0].serial;

  selectUsbDevice(targetSerial, data, skipTetherSync);
}

function selectUsbDevice(serial, dataContext = null, skipTetherSync = false) {
  state.selectedUsbSerial = serial;
  const dev = state.usbDevices.find((d) => d.serial === serial) || state.usbDevices[0];
  state.selectedUsbDevice = dev;

  const selectEl = byId("usbDeviceSelect");
  if (selectEl && selectEl.value !== serial) {
    selectEl.value = serial;
  }

  // Highlight card
  const container = byId("usbDevicesContainer");
  if (container) {
    container.querySelectorAll(".usb-device-card").forEach((card) => {
      if (card.getAttribute("data-serial") === serial) {
        card.classList.add("selected");
      } else {
        card.classList.remove("selected");
      }
    });
  }

  // Synchronize Tethering Card
  if (dev) {
    if (dev.platform === "android" && state.tetherPlatform !== "android") {
      switchTetherPlatform("android");
    } else if (dev.platform === "ios" && state.tetherPlatform !== "ios") {
      switchTetherPlatform("ios");
    }
    updateTetherDeviceDisplay();
  }

  if (!dev) return;

  const androidBox = byId("androidActionsBox");
  const iosBox = byId("iosActionsBox");

  if (dev.platform === "android") {
    androidBox?.classList.remove("hidden");
    iosBox?.classList.add("hidden");
  } else {
    androidBox?.classList.add("hidden");
    iosBox?.classList.remove("hidden");

    // Configure iOS display
    const iosNameEl = byId("iosDeviceName");
    if (iosNameEl) iosNameEl.textContent = dev.name || "Apple iPhone";

    const iosPill = byId("iosNetworkPill");
    const iosDirectUrl = byId("iosDirectUrl");
    const net = dev.usb_network || (dataContext && dataContext.ios_usb_network);
    if (net && net.mac_ip) {
      const directUrl = `http://${net.mac_ip}:${state.localAppPort || 5000}`;
      if (iosDirectUrl) iosDirectUrl.textContent = directUrl;
      if (iosPill) iosPill.classList.remove("hidden");
    } else {
      if (iosPill) iosPill.classList.add("hidden");
    }
  }

  // Update Status Pill
  if (state.connectionMode === "usb") {
    const badge = byId("connectionStatus");
    if (badge) {
      badge.classList.add("connected");
      badge.textContent = `✓ USB: ${dev.name || dev.model}`;
    }
  }

  if (!skipTetherSync) {
    checkTetheringStatus();
  }
}

async function sendSelectedToAndroid() {
  const dev = state.selectedUsbDevice;
  if (!dev || dev.platform !== "android") {
    Toast.error("Please select an Android device.");
    return;
  }

  const selectedItems = state.outbox.filter((item) => state.selected.has(item.file_id));
  const totalCount = selectedItems.length;
  if (!totalCount) {
    Toast.error("Select at least one file from Outbox to send to Android.");
    return;
  }

  const targetDir = byId("androidTargetDir")?.value?.trim() || "/sdcard/Download";
  const btn = byId("sendToAndroidUsbBtn");
  const mainSendBtn = byId("sendFiles");
  if (btn) setButtonLoading(btn, true);
  if (mainSendBtn) setButtonLoading(mainSendBtn, true);

  state.currentOperation = "send";
  state.cancelRequested = false;
  state.transferStartTime = Date.now();

  showTransferProgress();
  const topBadge = byId("transferBadge");
  if (topBadge) {
    topBadge.textContent = "USB Sending";
    topBadge.className = "status-badge status-active";
    topBadge.style.background = "#10b981";
    topBadge.style.color = "#ffffff";
  }

  const totalTransferBytes = selectedItems.reduce((sum, f) => sum + (f.size || 0), 0);

  const transferDetails = byId("transferDetails");
  if (transferDetails) transferDetails.style.display = "block";

  const totalFileSizeEl = byId("totalFileSize");
  if (totalFileSizeEl) totalFileSizeEl.textContent = fmtBytes(totalTransferBytes);

  const currentFileSizeEl = byId("currentFileSize");
  if (currentFileSizeEl) currentFileSizeEl.textContent = `0 B / ${fmtBytes(totalTransferBytes)} (0%)`;

  const filesCompletedEl = byId("filesCompleted");
  if (filesCompletedEl) filesCompletedEl.textContent = `0 / ${totalCount}`;

  const cancelBtn = byId("cancelTransfer");
  if (cancelBtn) cancelBtn.disabled = false;

  const filenameEl = byId("currentFileName");
  if (filenameEl) filenameEl.textContent = selectedItems[0]?.name || "Transferring...";

  try {
    const res = await fetchJSON("/api/usb/android/send", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        serial: dev.serial,
        file_ids: selectedItems.map((f) => f.file_id),
        target_dir: targetDir,
      }),
    });

    if (!res || !res.ok) {
      Toast.error(res?.error || "Failed to start transfer to Android.");
      markTransferCompleted(0, 0);
      return;
    }

    const transferId = res.transfer_id;
    state.usbTransferId = transferId;

    await monitorUsbTransfer(transferId, totalTransferBytes, totalCount, targetDir, "android");
  } catch (err) {
    console.error("USB send error:", err);
    Toast.error(`Transfer error: ${err.message}`);
    markTransferCompleted(0, 0);
  } finally {
    if (btn) setButtonLoading(btn, false);
    if (mainSendBtn) setButtonLoading(mainSendBtn, false);
    state.currentOperation = null;
    state.usbTransferId = null;
  }
}

async function monitorUsbTransfer(transferId, totalBytes, totalCount, targetDir, platform = "android") {
  const apiPrefix = `/api/usb/${platform === "ios" ? "ios" : "android"}`;
  return new Promise((resolve) => {
    let checkInterval = null;
    checkInterval = setInterval(async () => {
      if (state.cancelRequested) {
        clearInterval(checkInterval);
        try {
          await fetchJSON(`${apiPrefix}/cancel`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ transfer_id: transferId }),
          });
        } catch (_) {}
        markTransferCompleted(0, 0);
        resolve();
        return;
      }

      try {
        const res = await fetchJSON(`${apiPrefix}/transfer-status?id=${encodeURIComponent(transferId)}`);
        if (!res || !res.ok || !res.transfer) {
          clearInterval(checkInterval);
          resolve();
          return;
        }

        const t = res.transfer;
        const bytesDone = t.bytes_transferred || 0;
        const bytesTotal = t.total_bytes || totalBytes;
        const pct = t.pct !== undefined ? t.pct : Math.min(100, (bytesDone / Math.max(bytesTotal, 1)) * 100);
        const speedBps = (t.speed_mbps || 0) * 1024 * 1024;

        let etaText = "ETA: --";
        if (t.eta_seconds !== null && t.eta_seconds !== undefined && t.eta_seconds >= 0) {
          const m = Math.floor(t.eta_seconds / 60);
          const s = t.eta_seconds % 60;
          etaText = m > 0 ? `ETA: ${m}m ${s}s` : `ETA: ${s}s`;
        }

        const filesText = `${t.transferred_count || 0} / ${totalCount}`;
        const currentFile = t.current_file_name || "";

        updateProgressDisplay(pct, speedBps, bytesDone, bytesTotal, etaText, filesText, currentFile);

        if (t.status === "completed") {
          clearInterval(checkInterval);
          updateProgressDisplay(100, speedBps, bytesTotal, bytesTotal, "ETA: Done", `${totalCount} / ${totalCount}`, "Completed");
          playSuccessChime();
          const speedText = t.speed_mbps ? ` at ${t.speed_mbps} MB/s` : "";
          Toast.success(`🎉 Transferred ${totalCount} file(s) to ${targetDir}${speedText}!`);
          markTransferCompleted(bytesTotal, totalCount, `USB Transfer Complete`);
          state.selected.clear();
          renderOutbox();
          resolve();
        } else if (t.status === "failed") {
          clearInterval(checkInterval);
          Toast.error(`Transfer failed: ${t.error || (t.failed && t.failed[0]?.error) || "USB Error"}`);
          markTransferCompleted(0, 0);
          resolve();
        } else if (t.status === "cancelled") {
          clearInterval(checkInterval);
          Toast.info("⚠️ Transfer cancelled");
          markTransferCompleted(0, 0);
          resolve();
        }
      } catch (err) {
        clearInterval(checkInterval);
        resolve();
      }
    }, 350);
  });
}

async function enableUsbReverseTunnel() {
  const dev = state.selectedUsbDevice;
  if (!dev || dev.platform !== "android") {
    Toast.error("Please select an Android device.");
    return;
  }

  const btn = byId("enableReverseTunnelBtn");
  if (btn) setButtonLoading(btn, true);

  try {
    const res = await fetchJSON("/api/usb/android/reverse-tunnel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        serial: dev.serial,
        app_port: state.localAppPort || 5000,
        tcp_port: state.localTcpPort || 9009,
      }),
    });

    if (res.ok) {
      const banner = byId("androidTunnelInfo");
      if (banner) banner.classList.remove("hidden");
      Toast.success(`🌐 USB Web Link activated! Open http://localhost:${state.localAppPort || 5000} on your phone.`);
    } else {
      Toast.error(`Could not activate USB link: ${res.errors?.join(", ") || res.error}`);
    }
  } catch (err) {
    Toast.error(`Failed enabling reverse tunnel: ${err.message}`);
  } finally {
    if (btn) setButtonLoading(btn, false);
  }
}

async function sendSelectedToIos() {
  const dev = state.selectedUsbDevice;
  const selectedItems = state.outbox.filter((item) => state.selected.has(item.file_id));
  if (!selectedItems.length) {
    Toast.error("Select at least one file from Outbox to send to iPhone.");
    return;
  }

  // Prefer direct USB push when pymobiledevice3 is ready and a USB target path is set
  const targetDir = byId("iosTargetDir")?.value?.trim() || "/Downloads";
  if (dev && dev.platform === "ios" && dev.usb_file_transfer_ready !== false) {
    const btn = byId("sendToIosUsbBtn");
    const mainSendBtn = byId("sendFiles");
    if (btn) setButtonLoading(btn, true);
    if (mainSendBtn) setButtonLoading(mainSendBtn, true);

    state.currentOperation = "send";
    state.cancelRequested = false;
    state.transferStartTime = Date.now();

    showTransferProgress();
    const topBadge = byId("transferBadge");
    if (topBadge) {
      topBadge.textContent = "iPhone USB Sending";
      topBadge.className = "status-badge status-active";
      topBadge.style.background = "#10b981";
      topBadge.style.color = "#ffffff";
    }

    const totalCount = selectedItems.length;
    const totalTransferBytes = selectedItems.reduce((sum, f) => sum + (f.size || 0), 0);

    const transferDetails = byId("transferDetails");
    if (transferDetails) transferDetails.style.display = "block";
    const totalFileSizeEl = byId("totalFileSize");
    if (totalFileSizeEl) totalFileSizeEl.textContent = fmtBytes(totalTransferBytes);
    const currentFileSizeEl = byId("currentFileSize");
    if (currentFileSizeEl) currentFileSizeEl.textContent = `0 B / ${fmtBytes(totalTransferBytes)} (0%)`;
    const filesCompletedEl = byId("filesCompleted");
    if (filesCompletedEl) filesCompletedEl.textContent = `0 / ${totalCount}`;
    const cancelBtn = byId("cancelTransfer");
    if (cancelBtn) cancelBtn.disabled = false;
    const filenameEl = byId("currentFileName");
    if (filenameEl) filenameEl.textContent = selectedItems[0]?.name || "Transferring...";

    try {
      const res = await fetchJSON("/api/usb/ios/push", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          serial: dev.serial,
          file_ids: selectedItems.map((f) => f.file_id),
          target_dir: targetDir,
        }),
      });

      if (!res || !res.ok) {
        Toast.error(res?.error || "Failed to start transfer to iPhone.");
        markTransferCompleted(0, 0);
        return;
      }

      const transferId = res.transfer_id;
      state.usbTransferId = transferId;
      await monitorUsbTransfer(transferId, totalTransferBytes, totalCount, targetDir, "ios");
      return;
    } catch (err) {
      Toast.error(`iPhone USB transfer failed: ${err.message}`);
      markTransferCompleted(0, 0);
      return;
    } finally {
      if (btn) setButtonLoading(btn, false);
      if (mainSendBtn) setButtonLoading(mainSendBtn, false);
      state.currentOperation = null;
      state.usbTransferId = null;
    }
  }

  return revealSelectedInFinderForIos();
}

async function revealSelectedInFinderForIos() {
  const dev = state.selectedUsbDevice;
  const selectedItems = state.outbox.filter((item) => state.selected.has(item.file_id));
  if (!selectedItems.length) {
    Toast.error("Select at least one file from Outbox to share with iPhone.");
    return;
  }

  const btn = byId("revealIosFinderBtn") || byId("sendToIosUsbBtn");
  const mainSendBtn = byId("sendFiles");
  if (btn) setButtonLoading(btn, true);
  if (mainSendBtn) setButtonLoading(mainSendBtn, true);

  try {
    const res = await fetchJSON("/api/usb/ios/send", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        serial: dev ? dev.serial : "",
        file_ids: selectedItems.map((f) => f.file_id),
      }),
    });

    if (res.ok) {
      playSuccessChime();
      if (res.direct_usb_url) {
        Toast.success(`🍏 USB Link active! Open ${res.direct_usb_url} on iPhone for direct download.`);
      } else if (res.native_finder_revealed) {
        Toast.success(`🍏 Files revealed in Finder! Drag to iPhone Files or use AirDrop.`);
      } else {
        Toast.success(`🍏 Prepared ${selectedItems.length} file(s) for iPhone.`);
      }
    } else {
      Toast.error(`iPhone sharing error: ${res.error}`);
    }
  } catch (err) {
    Toast.error(`iPhone transfer failed: ${err.message}`);
  } finally {
    if (btn) setButtonLoading(btn, false);
    if (mainSendBtn) setButtonLoading(mainSendBtn, false);
  }
}

function openRemoteFilesModal(platform = "android", initialPath = null) {
  const dev = state.selectedUsbDevice;
  if (!dev || dev.platform !== platform) {
    Toast.error(`Please select a connected ${platform === "ios" ? "iPhone" : "Android"} device first.`);
    return;
  }

  state.remoteBrowserPlatform = platform;

  const modal = byId("androidFilesModal");
  if (!modal) return;
  modal.classList.remove("hidden");

  const iconEl = byId("remoteFilesModalIcon");
  const titleEl = byId("androidFilesModalTitle");
  const loadingTextEl = byId("androidFilesLoadingText");
  const androidChips = byId("androidQuickChips");
  const iosChips = byId("iosQuickChips");
  const pathInput = byId("androidPathInput");

  if (platform === "ios") {
    if (iconEl) iconEl.textContent = "🍏";
    if (titleEl) titleEl.textContent = `Browse iPhone Storage (${dev.name || "iPhone"})`;
    if (loadingTextEl) loadingTextEl.textContent = "Reading files from iPhone over USB...";
    if (androidChips) androidChips.classList.add("hidden");
    if (iosChips) iosChips.classList.remove("hidden");
    if (pathInput) pathInput.placeholder = "/DCIM or /Apps";
    const startPath = initialPath || state.currentIosRemotePath || "/DCIM";
    loadAndroidRemoteDirectory(startPath);
  } else {
    if (iconEl) iconEl.textContent = "🤖";
    if (titleEl) titleEl.textContent = "Browse Android Device Storage";
    if (loadingTextEl) loadingTextEl.textContent = "Reading files from Android device...";
    if (androidChips) androidChips.classList.remove("hidden");
    if (iosChips) iosChips.classList.add("hidden");
    if (pathInput) pathInput.placeholder = "/sdcard";
    const startPath = initialPath || state.currentAndroidRemotePath || "/sdcard";
    loadAndroidRemoteDirectory(startPath);
  }
}

function openAndroidFilesModal() {
  openRemoteFilesModal("android");
}

function openIosFilesModal(initialPath = null) {
  openRemoteFilesModal("ios", initialPath);
}

function closeAndroidFilesModal() {
  const modal = byId("androidFilesModal");
  if (modal) modal.classList.add("hidden");
  state.selectedAndroidRemoteFiles.clear();
}

function renderAndroidBreadcrumbs(path) {
  const container = byId("androidBreadcrumbs");
  if (!container) return;
  container.innerHTML = "";

  const isIos = state.remoteBrowserPlatform === "ios";
  const raw = (path || (isIos ? "/DCIM" : "/sdcard")).trim();
  const crumbs = [];

  if (isIos && raw.startsWith("app://")) {
    crumbs.push({ label: "💾 Media Root", path: "/" });
    crumbs.push({ label: "📱 Apps", path: "/Apps" });
    const rest = raw.slice("app://".length).replace(/^\/+/, "");
    const segs = rest.split("/").filter(Boolean);
    if (segs.length > 0) {
      const bundleId = segs[0];
      let curSub = "";
      if (segs.length === 1) {
        crumbs.push({ label: bundleId, path: `app://${bundleId}/Documents` });
      } else {
        segs.slice(1).forEach((seg, idx) => {
          curSub += "/" + seg;
          const label = idx === 0 ? `${bundleId} (${seg})` : seg;
          crumbs.push({ label, path: `app://${bundleId}${curSub}` });
        });
      }
    }
  } else {
    const clean = raw.replace(/\/+/g, "/").replace(/\/$/, "") || "/";
    if (clean === "/") {
      crumbs.push({ label: isIos ? "💾 Media Root (/)" : "💾 Root (/)", path: "/" });
    } else if (!isIos && clean.startsWith("/sdcard")) {
      crumbs.push({ label: "📱 Internal Storage", path: "/sdcard" });
      const rest = clean.slice("/sdcard".length).replace(/^\//, "");
      if (rest) {
        let currentSub = "/sdcard";
        rest.split("/").forEach((seg) => {
          if (!seg) return;
          currentSub += "/" + seg;
          crumbs.push({ label: seg, path: currentSub });
        });
      }
    } else {
      let currentSub = "";
      clean.split("/").forEach((seg, idx) => {
        if (!seg && idx === 0) {
          crumbs.push({ label: isIos ? "💾 Media Root" : "💾 Root", path: "/" });
          return;
        }
        if (!seg) return;
        currentSub += "/" + seg;
        crumbs.push({ label: seg, path: currentSub });
      });
    }
  }

  crumbs.forEach((crumb, idx) => {
    if (idx > 0) {
      const sep = document.createElement("span");
      sep.className = "breadcrumb-separator";
      sep.textContent = " › ";
      container.appendChild(sep);
    }

    const item = document.createElement("span");
    const isLast = idx === crumbs.length - 1;
    item.className = isLast ? "breadcrumb-item breadcrumb-active" : "breadcrumb-item";
    item.textContent = crumb.label;
    if (!isLast) {
      item.title = `Navigate to ${crumb.path}`;
      item.addEventListener("click", () => {
        loadAndroidRemoteDirectory(crumb.path);
      });
    }
    container.appendChild(item);
  });
}

async function loadAndroidRemoteDirectory(path) {
  const platform = state.remoteBrowserPlatform || "android";
  const dev = state.selectedUsbDevice;
  if (!dev || dev.platform !== platform) return;

  const loadingEl = byId("androidFilesLoading");
  const listEl = byId("androidFilesList");
  if (loadingEl) loadingEl.style.display = "block";
  if (listEl) listEl.innerHTML = "";

  if (platform === "ios") {
    state.currentIosRemotePath = path;
  } else {
    state.currentAndroidRemotePath = path;
  }
  state.selectedAndroidRemoteFiles.clear();
  updateAndroidSelectedCount();

  const pathInput = byId("androidPathInput");
  if (pathInput) pathInput.value = path;
  renderAndroidBreadcrumbs(path);

  // Highlight active quick chip
  const chipsContainerId = platform === "ios" ? "iosQuickChips" : "androidQuickChips";
  document.querySelectorAll(`#${chipsContainerId} .path-chip`).forEach((chip) => {
    if (chip.getAttribute("data-path") === path) {
      chip.classList.add("active");
    } else {
      chip.classList.remove("active");
    }
  });

  try {
    const data = await fetchJSON(
      `/api/usb/${platform}/files?serial=${encodeURIComponent(dev.serial)}&path=${encodeURIComponent(path)}`,
    );

    if (!data.ok) {
      throw new Error(data.error || "Cannot list directory");
    }

    if (data.path) {
      if (platform === "ios") state.currentIosRemotePath = data.path;
      else state.currentAndroidRemotePath = data.path;
      if (pathInput) pathInput.value = data.path;
      renderAndroidBreadcrumbs(data.path);
    }

    state.androidParentPath = data.parent_path || null;
    state.androidRemoteItems = data.items || [];
    renderAndroidRemoteFiles(state.androidRemoteItems);
  } catch (err) {
    if (listEl) {
      listEl.innerHTML = `<li style="padding: 14px; color: #ef4444; text-align: center;">⚠️ ${err.message}</li>`;
    }
  } finally {
    if (loadingEl) loadingEl.style.display = "none";
  }
}

function renderAndroidRemoteFiles(items) {
  const listEl = byId("androidFilesList");
  if (!listEl) return;
  listEl.innerHTML = "";

  // Parent directory link if available
  if (state.androidParentPath) {
    const parentLi = document.createElement("li");
    parentLi.className = "android-dir-row android-parent-row";
    parentLi.innerHTML = `
      <div class="file-info" style="cursor: pointer; width: 100%;">
        <span class="file-badge-type badge-default">⬆️ UP</span>
        <span style="font-weight: 700; color: var(--primary);">.. (Parent Directory)</span>
      </div>
    `;
    parentLi.addEventListener("click", () => {
      loadAndroidRemoteDirectory(state.androidParentPath);
    });
    listEl.appendChild(parentLi);
  }

  if (items.length === 0) {
    listEl.innerHTML += `<li style="padding: 14px; color: var(--text-muted); text-align: center;">📂 This folder is empty</li>`;
    return;
  }

  items.forEach((item, index) => {
    const li = document.createElement("li");
    const isDir = Boolean(item.is_dir);
    li.className = isDir ? "android-dir-row" : "android-file-row";
    li.setAttribute("data-path", item.path);
    li.dataset.index = index;
    const isSelected = state.selectedAndroidRemoteFiles.has(item.path);
    if (isSelected) li.classList.add("selected");

    const infoDiv = document.createElement("div");
    infoDiv.className = "file-info";

    // Checkbox to select for import
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = isSelected;
    cb.addEventListener("change", (e) => {
      e.stopPropagation();
      if (cb.checked) {
        state.selectedAndroidRemoteFiles.add(item.path);
        li.classList.add("selected");
      } else {
        state.selectedAndroidRemoteFiles.delete(item.path);
        li.classList.remove("selected");
      }
      updateAndroidSelectedCount();
    });
    infoDiv.appendChild(cb);

    const badgeSpan = document.createElement("span");
    badgeSpan.className = "file-badge-type badge-default";
    badgeSpan.textContent = isDir ? "📁 DIR" : "📄 FILE";
    infoDiv.appendChild(badgeSpan);

    const nameSpan = document.createElement("span");
    nameSpan.style.fontWeight = isDir ? "600" : "500";
    nameSpan.textContent = isDir ? `${item.name}/` : `${item.name} (${fmtBytes(item.size)})`;
    infoDiv.appendChild(nameSpan);

    if (isDir) {
      const openHint = document.createElement("span");
      openHint.className = "folder-open-hint";
      openHint.textContent = "Open ➔";
      infoDiv.appendChild(openHint);

      // Clicking folder row navigates inside
      li.style.cursor = "pointer";
      li.title = `Click to enter ${item.name}/`;
      li.addEventListener("click", (e) => {
        if (_justFinishedDragSelect) return;
        if (e.target.tagName === "INPUT") return;
        loadAndroidRemoteDirectory(item.path);
      });
    } else {
      li.addEventListener("click", (e) => {
        if (_justFinishedDragSelect) return;
        if (e.target.tagName !== "INPUT") {
          cb.checked = !cb.checked;
          if (cb.checked) {
            state.selectedAndroidRemoteFiles.add(item.path);
            li.classList.add("selected");
          } else {
            state.selectedAndroidRemoteFiles.delete(item.path);
            li.classList.remove("selected");
          }
          updateAndroidSelectedCount();
        }
      });
    }

    li.appendChild(infoDiv);
    listEl.appendChild(li);
  });
}

function updateAndroidSelectedCount() {
  const countEl = byId("androidSelectedCount");
  if (countEl) {
    countEl.textContent = `${state.selectedAndroidRemoteFiles.size} item(s) selected`;
  }
}

function markAndroidListItemCompleted(remotePath) {
  const listEl = byId("androidFilesList");
  if (!listEl) return;
  const row = listEl.querySelector(`li[data-path="${CSS.escape(remotePath)}"]`);
  if (row) {
    const cb = row.querySelector("input[type='checkbox']");
    if (cb) cb.checked = false;
    row.classList.add("file-item-done");
    const badge = row.querySelector(".file-badge-type");
    if (badge) {
      badge.className = "file-badge-type badge-done";
      badge.textContent = "✅ DONE";
    }
  }
}

async function pullSelectedAndroidFiles() {
  const platform = state.remoteBrowserPlatform || "android";
  const dev = state.selectedUsbDevice;
  if (!dev || dev.platform !== platform) return;

  const apiPrefix = `/api/usb/${platform === "ios" ? "ios" : "android"}`;
  const remotePaths = [...state.selectedAndroidRemoteFiles];
  const totalCount = remotePaths.length;
  if (!totalCount) {
    Toast.error(`Select at least one file from your ${platform === "ios" ? "iPhone" : "Android device"} to import.`);
    return;
  }

  const btn = byId("androidPullBtn");
  const progressBox = byId("androidTransferProgress");
  const statusEl = byId("androidTransferStatus");
  const speedEl = byId("androidTransferSpeed");
  const inboxCountEl = byId("androidInboxCount");
  const remainingCountEl = byId("androidRemainingCount");
  const percentEl = byId("androidPercent");
  const barEl = byId("androidTransferBar");
  const cancelBtn = byId("androidCancelPullBtn");

  if (btn) setButtonLoading(btn, true);
  if (progressBox) progressBox.classList.remove("hidden");
  if (barEl) barEl.style.width = "0%";
  if (inboxCountEl) inboxCountEl.textContent = "0";
  if (remainingCountEl) remainingCountEl.textContent = String(totalCount);
  if (percentEl) percentEl.textContent = "0%";
  if (speedEl) speedEl.textContent = "⚡ Starting...";

  // Also sync top dashboard HUD
  const topBadge = byId("transferBadge");
  const topSpeedBadge = byId("speedBadge");
  const topBar = byId("bar");
  const topProgressPct = byId("progressPercent");
  const topFileName = byId("currentFileName");
  const topFilesCompleted = byId("filesCompleted");
  const topDetails = byId("transferDetails");

  if (topBadge) {
    topBadge.textContent = platform === "ios" ? "iPhone USB Import" : "USB Import";
    topBadge.className = "status-badge status-active";
    topBadge.style.background = "#10b981";
    topBadge.style.color = "#fff";
  }
  if (topBar) {
    topBar.style.width = "0%";
    if (topBar.parentElement) topBar.parentElement.classList.remove("hidden");
  }
  if (topDetails) topDetails.style.display = "block";
  if (topProgressPct) topProgressPct.classList.remove("hidden");
  if (topFilesCompleted) topFilesCompleted.textContent = `0 / ${totalCount}`;

  let transferId = null;
  try {
    const res = await fetchJSON(`${apiPrefix}/pull`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        serial: dev.serial,
        remote_paths: remotePaths,
      }),
    });

    if (!res || !res.ok || !res.transfer_id) {
      Toast.error(res?.error || "Could not start USB file import.");
      if (btn) setButtonLoading(btn, false);
      if (progressBox) progressBox.classList.add("hidden");
      return;
    }
    transferId = res.transfer_id;
  } catch (err) {
    Toast.error("Failed starting import: " + err.message);
    if (btn) setButtonLoading(btn, false);
    if (progressBox) progressBox.classList.add("hidden");
    return;
  }

  if (cancelBtn) {
    cancelBtn.onclick = async () => {
      cancelBtn.disabled = true;
      cancelBtn.textContent = "Stopping...";
      Toast.info("Canceling import...");
      await fetchJSON(`${apiPrefix}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ transfer_id: transferId }),
      }).catch(() => {});
    };
    cancelBtn.disabled = false;
    cancelBtn.textContent = "⏹️ Stop";
  }

  let isRunning = true;
  let finalStatus = "completed";
  let finalCompleted = 0;
  let effectiveTotal = totalCount;

  while (isRunning) {
    await new Promise((r) => setTimeout(r, 400));
    try {
      const statusRes = await fetchJSON(`${apiPrefix}/transfer-status?id=${encodeURIComponent(transferId)}`);
      if (!statusRes || !statusRes.ok || !statusRes.transfer) continue;

      const t = statusRes.transfer;
      effectiveTotal = Math.max(t.total_files || 0, totalCount);
      const curIdx = t.current_file_index || 1;
      const curName = t.current_file_name || "";
      const pct = Math.min(100, Math.round(t.pct || 0));
      finalCompleted = t.transferred_count || 0;
      const remaining = Math.max(0, effectiveTotal - finalCompleted);
      const speedText = t.speed_mbps ? `⚡ ${t.speed_mbps} MB/s` : `⚡ Transferring...`;

      // Update live stats in the Modal HUD
      if (statusEl) statusEl.textContent = `(${curIdx}/${effectiveTotal}) ${curName}`;
      if (speedEl) speedEl.textContent = speedText;
      if (inboxCountEl) inboxCountEl.textContent = String(finalCompleted);
      if (remainingCountEl) remainingCountEl.textContent = String(remaining);
      if (percentEl) percentEl.textContent = `${pct}%`;
      if (barEl) barEl.style.width = `${pct}%`;

      // Update live stats in Top HUD
      if (topFileName) topFileName.textContent = `📥 (${curIdx}/${effectiveTotal}) ${curName}`;
      if (topSpeedBadge) {
        topSpeedBadge.classList.remove("hidden");
        topSpeedBadge.textContent = speedText;
      }
      if (topBar) topBar.style.width = `${pct}%`;
      if (topProgressPct) topProgressPct.textContent = `${pct}%`;
      if (topFilesCompleted) topFilesCompleted.textContent = `${finalCompleted} / ${effectiveTotal}`;

      // Mark row visually done in real time
      if (t.transferred && t.transferred.length > 0) {
        t.transferred.forEach((item) => {
          if (item.remote_path) {
            state.selectedAndroidRemoteFiles.delete(item.remote_path);
            markAndroidListItemCompleted(item.remote_path);
          }
        });
        updateAndroidSelectedCount();
      }

      if (t.status === "completed" || t.status === "failed" || t.status === "cancelled") {
        isRunning = false;
        finalStatus = t.status;
        if (t.status === "completed") {
          playSuccessChime();
          const speedNote = t.speed_mbps ? ` at ${t.speed_mbps} MB/s` : "";
          Toast.success(`🎉 Successfully imported ${finalCompleted} file(s) into Mac Inbox${speedNote}!`);
          if (statusEl) statusEl.textContent = `✅ All ${finalCompleted} file(s) imported into Inbox!`;
        } else if (t.status === "cancelled") {
          Toast.info(`Import stopped. Imported ${finalCompleted} file(s).`);
          if (statusEl) statusEl.textContent = `Stopped: ${finalCompleted} of ${effectiveTotal} file(s) imported`;
        } else {
          Toast.error(t.error || "Import failed.");
          if (statusEl) statusEl.textContent = `Failed: ${t.error || "Unknown error"}`;
        }
        await refreshInbox().catch(() => {});
      }
    } catch (pollErr) {
      console.debug("Pull progress error:", pollErr);
    }
  }

  // Update final state
  if (barEl) barEl.style.width = finalStatus === "completed" ? "100%" : `${barEl.style.width}`;
  if (percentEl && finalStatus === "completed") percentEl.textContent = "100%";
  if (remainingCountEl && finalStatus === "completed") remainingCountEl.textContent = "0";

  if (topBar && finalStatus === "completed") topBar.style.width = "100%";
  if (topProgressPct && finalStatus === "completed") topProgressPct.textContent = "100%";
  if (topFilesCompleted) topFilesCompleted.textContent = `${finalCompleted} / ${effectiveTotal}`;

  if (btn) setButtonLoading(btn, false);
  setTimeout(() => {
    if (progressBox) progressBox.classList.add("hidden");
    if (topBadge) {
      topBadge.textContent = "Idle";
      topBadge.className = "status-badge status-idle";
      topBadge.style.background = "";
      topBadge.style.color = "";
    }
    if (topSpeedBadge) topSpeedBadge.classList.add("hidden");
    if (topBar && topBar.parentElement) topBar.parentElement.classList.add("hidden");
    if (topProgressPct) topProgressPct.classList.add("hidden");
    if (topFileName) topFileName.textContent = "";
  }, 4000);
}

// =============================================================================
// WIRED USB INTERNET SHARING & TETHERING (PHONE TO MAC - ANDROID & IPHONE)
// =============================================================================

let tetherPollInterval = null;
if (!state.tetherPlatform) {
  state.tetherPlatform = "android";
}

function switchTetherPlatform(platform) {
  state.tetherPlatform = platform;
  const tabAndroid = byId("tetherTabAndroid");
  const tabIos = byId("tetherTabIos");
  const iosGuideBox = byId("tetherIosGuideBox");
  const requestBanner = byId("tetherRequestBanner");
  const requestBtn = byId("requestTetherBtn");
  const openSettingsBtn = byId("openTetherSettingsDirectBtn");

  if (tabAndroid) tabAndroid.classList.toggle("active", platform === "android");
  if (tabIos) tabIos.classList.toggle("active", platform === "ios");

  if (platform === "android") {
    if (iosGuideBox) iosGuideBox.classList.add("hidden");
    if (state.isRequestingTether && requestBanner) {
      requestBanner.classList.remove("hidden");
    }
    if (requestBtn && !state.isTethered) {
      requestBtn.innerHTML = `<span>⚡ Request Android Internet via USB</span><span class="btn-spinner"></span>`;
    }
    if (openSettingsBtn) {
      openSettingsBtn.textContent = "⚙️ Phone Settings";
      openSettingsBtn.title = "Open Tethering settings on Android phone";
    }
  } else {
    // iPhone mode
    if (iosGuideBox) iosGuideBox.classList.remove("hidden");
    if (requestBanner) requestBanner.classList.add("hidden");
    if (requestBtn && !state.isTethered) {
      requestBtn.innerHTML = `<span>⚡ Connect iPhone Internet via USB</span><span class="btn-spinner"></span>`;
    }
    if (openSettingsBtn) {
      openSettingsBtn.textContent = "⚙️ Mac Network Settings";
      openSettingsBtn.title = "Open macOS Network Settings for iPhone USB interface";
    }
  }

  // Update device label
  updateTetherDeviceDisplay();
}

function updateTetherDeviceDisplay() {
  const devNameEl = byId("tetherDevName");
  const devSubEl = byId("tetherDevSub");
  const devIconEl = byId("tetherDevIcon");

  const isIosMode = state.tetherPlatform === "ios";
  const dev = state.selectedUsbDevice;

  if (dev) {
    const isDevIos = dev.platform === "ios";
    if (devNameEl) {
      devNameEl.textContent = `${dev.name || dev.model} (${isDevIos ? 'iPhone' : 'Android'})`;
    }
    if (devSubEl) {
      devSubEl.textContent = `Connected over USB cable · Serial: ${dev.serial || 'USB'}`;
    }
    if (devIconEl) {
      devIconEl.textContent = isDevIos ? '🍏' : '🤖';
    }
  } else {
    if (devNameEl) {
      devNameEl.textContent = isIosMode ? "Scanning for iPhone..." : "Scanning for Android Phone...";
    }
    if (devSubEl) {
      devSubEl.textContent = isIosMode
        ? "Plug iPhone via USB cable & tap 'Trust This Computer'"
        : "Plug Android via USB cable with USB Debugging enabled";
    }
    if (devIconEl) {
      devIconEl.textContent = isIosMode ? "🍏" : "🤖";
    }
  }
}

function syncTetherFeatureUI(enabled) {
  state.tetherFeatureEnabled = Boolean(enabled);
  const masterToggle = byId("tetherFeatureMasterToggle");
  const stateBadge = byId("tetherFeatureStateBadge");
  const bodyContainer = byId("tetherFeatureBodyContainer");
  const disabledBox = byId("tetherFeatureDisabledBox");

  if (masterToggle && document.activeElement !== masterToggle) {
    masterToggle.checked = state.tetherFeatureEnabled;
  }

  if (stateBadge) {
    if (state.tetherFeatureEnabled) {
      stateBadge.textContent = "Enabled";
      stateBadge.className = "status-badge status-connected";
      stateBadge.style.background = "";
      stateBadge.style.color = "";
    } else {
      stateBadge.textContent = "Disabled";
      stateBadge.className = "status-badge status-disconnected";
      stateBadge.style.background = "rgba(100, 116, 139, 0.2)";
      stateBadge.style.color = "var(--text-muted)";
    }
  }

  if (bodyContainer) {
    if (state.tetherFeatureEnabled) {
      bodyContainer.classList.remove("hidden");
    } else {
      bodyContainer.classList.add("hidden");
    }
  }

  if (disabledBox) {
    if (state.tetherFeatureEnabled) {
      disabledBox.classList.add("hidden");
    } else {
      disabledBox.classList.remove("hidden");
    }
  }
}

async function setTetherFeatureEnabled(enabled) {
  state.tetherFeatureEnabled = Boolean(enabled);
  syncTetherFeatureUI(enabled);
  try {
    const res = await fetchJSON("/api/usb/tether/feature", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    if (res && res.ok) {
      if (enabled) {
        Toast.success("⚡ USB Wired Internet feature turned ON.");
        await refreshTetheringAndDevices();
      } else {
        Toast.info("🔌 USB Wired Internet feature closed. Normal Mac networking restored.");
        state.isTethered = false;
        await refreshTetheringAndDevices();
      }
    }
  } catch (err) {
    console.debug("Failed toggling tether feature:", err);
    Toast.error("Failed to update feature setting.");
  }
}

async function refreshTetheringAndDevices(isManual = false) {
  const refreshBtn = byId("refreshTetherBtn");
  const statusBadge = byId("tetherStatusBadge");
  const requestBtn = byId("requestTetherBtn");
  const requestBanner = byId("tetherRequestBanner");
  const activeDashboard = byId("tetherActiveDashboard");
  const ifaceNameEl = byId("tetherIfaceName");
  const macIpEl = byId("tetherMacIp");
  const gatewayEl = byId("tetherGateway");
  const latencyBadge = byId("tetherLatencyBadge");
  const androidBadge = byId("androidCountBadge");
  const iosBadge = byId("iosCountBadge");

  if (isManual && refreshBtn) refreshBtn.classList.add("loading");

  try {
    const res = await fetchJSON("/api/usb/tether/status", {}, 8000);
    if (!res || !res.ok) return;

    // Sync Master USB Ethernet Feature state
    if (res.feature_enabled !== undefined) {
      syncTetherFeatureUI(res.feature_enabled);
    }

    // Update detected devices list & counts
    const androidDevs = res.android_devices || [];
    const iosDevs = res.ios_devices || [];
    const allDevs = res.all_devices || [];

    if (androidBadge && androidBadge.textContent !== String(androidDevs.length)) {
      androidBadge.textContent = String(androidDevs.length);
    }
    if (iosBadge && iosBadge.textContent !== String(iosDevs.length)) {
      iosBadge.textContent = String(iosDevs.length);
    }

    // Auto-detect platform if only one type is connected AND user has not manually picked a platform
    if (!state.userSelectedPlatform) {
      if (iosDevs.length > 0 && androidDevs.length === 0 && state.tetherPlatform !== "ios") {
        state.tetherPlatform = "ios";
        switchTetherPlatform("ios");
      } else if (androidDevs.length > 0 && iosDevs.length === 0 && state.tetherPlatform !== "android") {
        state.tetherPlatform = "android";
        switchTetherPlatform("android");
      }
    }

    // Synchronize USB device list & selected device (clearing stale device immediately on unplug)
    state.usbDevices = allDevs;
    if (allDevs.length === 0) {
      state.selectedUsbDevice = null;
      state.selectedUsbSerial = "";
    } else if (state.tetherPlatform === "ios" && iosDevs.length > 0) {
      state.selectedUsbDevice = iosDevs[0];
      state.selectedUsbSerial = iosDevs[0].serial;
    } else if (state.tetherPlatform === "android" && androidDevs.length > 0) {
      state.selectedUsbDevice = androidDevs[0];
      state.selectedUsbSerial = androidDevs[0].serial;
    } else if (res.detected_device) {
      state.selectedUsbDevice = res.detected_device;
      state.selectedUsbSerial = res.detected_device.serial || "";
    } else {
      state.selectedUsbDevice = allDevs[0];
      state.selectedUsbSerial = allDevs[0].serial || "";
    }

    renderUsbDevices({ all_devices: allDevs }, false, true);
    updateTetherDeviceDisplay();

    // Check tethering status
    const wasTethered = state.isTethered;
    state.isTethered = Boolean(res.is_tethered);

    if (res.is_tethered) {
      state.hasBeenTetheredOnce = true;
      if (!wasTethered && res.auto_connected) {
        Toast.success("⚡ USB Wire Connected! Full mobile internet active on Mac for all apps & browsers.");
        playSuccessChime();
      }
      if (tetherPollInterval) {
        clearInterval(tetherPollInterval);
        tetherPollInterval = null;
      }
      state.isRequestingTether = false;

      const act = res.active_interface || {};
      const activeBadge = byId("tetherActiveBadge");

      if (act.mode === "tetherkit") {
        if (activeBadge && activeBadge.textContent !== "🟢 WIRED ETHERNET (TETHERKIT)") activeBadge.textContent = "🟢 WIRED ETHERNET (TETHERKIT)";
        if (statusBadge && statusBadge.textContent !== "Active (TetherKit NIC)") statusBadge.textContent = "Active (TetherKit NIC)";
      } else if (act.mode === "native_usb" || act.mode === "ios_hotspot") {
        if (activeBadge && activeBadge.textContent !== "🟢 WIRED 5G ACTIVE") activeBadge.textContent = "🟢 WIRED 5G ACTIVE";
        if (statusBadge && statusBadge.textContent !== "Active (Wired 5G)") statusBadge.textContent = "Active (Wired 5G)";
      } else {
        // usb_tunnel
        if (activeBadge && activeBadge.textContent !== "🟢 WIRED USB TUNNEL (FULL MAC ACCESS)") activeBadge.textContent = "🟢 WIRED USB TUNNEL (FULL MAC ACCESS)";
        if (statusBadge && statusBadge.textContent !== "Active (Wired Internet)") statusBadge.textContent = "Active (Wired Internet)";
      }

      if (requestBanner) requestBanner.classList.add("hidden");
      if (activeDashboard) activeDashboard.classList.remove("hidden");

      if (ifaceNameEl && ifaceNameEl.textContent !== (act.name || act.interface || "USB Ethernet")) {
        ifaceNameEl.textContent = act.name || act.interface || "USB Ethernet";
      }
      if (macIpEl && macIpEl.textContent !== (act.ip || "--")) {
        macIpEl.textContent = act.ip || "--";
      }
      if (gatewayEl && gatewayEl.textContent !== (res.default_gateway || act.gateway || "--")) {
        gatewayEl.textContent = res.default_gateway || act.gateway || "--";
      }
      if (latencyBadge) {
        const latText = res.ping_ms ? `⚡ Latency: ${res.ping_ms} ms` : `⚡ Wired USB Link`;
        if (latencyBadge.textContent !== latText) latencyBadge.textContent = latText;
      }

      if (requestBtn) {
        requestBtn.className = "btn btn-primary btn-tether-main";
        const newHtml = `<span>🔌 Disconnect Mobile Internet</span><span class="btn-spinner"></span>`;
        if (requestBtn.innerHTML !== newHtml) requestBtn.innerHTML = newHtml;
      }

      if (isManual) {
        Toast.success(`🟢 Wired phone internet is active!${act.ip ? ` Mac IP: ${act.ip}` : ''}`);
      }
    } else {
      if (wasTethered) {
        Toast.info("🔌 USB cable unplugged. Normal Mac network settings restored.");
      }
      if (activeDashboard) activeDashboard.classList.add("hidden");

      if (state.isRequestingTether) {
        if (statusBadge) {
          statusBadge.textContent = "Connecting...";
          statusBadge.className = "status-badge status-idle";
          statusBadge.style.background = "#3b82f6";
          statusBadge.style.color = "#fff";
        }
        if (state.tetherPlatform === "android" && requestBanner) {
          requestBanner.classList.remove("hidden");
        }
      } else {
        if (statusBadge) {
          statusBadge.textContent = "Not Connected";
          statusBadge.className = "status-badge status-disconnected";
          statusBadge.style.background = "";
          statusBadge.style.color = "";
        }
        if (requestBanner) requestBanner.classList.add("hidden");
        if (requestBtn) {
          requestBtn.className = "btn btn-primary btn-tether-main";
          let btnLabel;
          if (state.hasBeenTetheredOnce || wasTethered) {
            btnLabel = "⚡ Reconnect Mobile Internet (USB)";
          } else {
            btnLabel = state.tetherPlatform === "ios"
              ? "⚡ Connect iPhone Internet via USB"
              : "⚡ Connect Mobile Internet (USB)";
          }
          const newHtml = `<span>${btnLabel}</span><span class="btn-spinner"></span>`;
          if (requestBtn.innerHTML !== newHtml) requestBtn.innerHTML = newHtml;
        }
      }

      if (isManual) {
        if (allDevs.length > 0) {
          const devName = state.selectedUsbDevice?.name || state.selectedUsbDevice?.model || "Phone";
          Toast.info(`📱 Found ${devName}. Ready to connect high-speed USB internet.`);
        } else {
          Toast.info("ℹ️ No USB phone detected yet. Plug in USB cable to connect.");
        }
      }
    }
  } catch (err) {
    console.debug("Tether status check error:", err);
    if (isManual) {
      Toast.error("Failed to check USB tethering status.");
    }
  } finally {
    if (isManual && refreshBtn) refreshBtn.classList.remove("loading");
  }
}

async function checkTetheringStatus(isManual = false) {
  return refreshTetheringAndDevices(isManual);
}

async function disconnectPhoneInternet() {
  const btn = byId("requestTetherBtn");
  if (btn) setButtonLoading(btn, true);

  try {
    const res = await fetchJSON("/api/usb/tether/disconnect", { method: "POST" });
    if (res && res.ok) {
      Toast.info("🔌 Mobile internet disconnected. Click 'Reconnect' whenever you want to connect again.");
      state.isTethered = false;
      state.hasBeenTetheredOnce = true;
      updateTetheringUI({
        ok: true,
        is_tethered: false,
        active_interface: null,
        all_tethered_interfaces: [],
        all_devices: state.usbDevices || [],
        feature_enabled: true,
      }, false);
      await refreshTetheringAndDevices();
    } else {
      Toast.error(res?.error || "Could not disconnect mobile internet.");
    }
  } catch (err) {
    Toast.error("Failed to disconnect mobile internet.");
  } finally {
    if (btn) setButtonLoading(btn, false);
  }
}

async function handleTetherMainButtonClick() {
  if (!state.tetherFeatureEnabled) {
    Toast.info("⚡ USB Wired Internet feature is currently closed. Turn the master switch ON first.");
    return;
  }
  if (state.isTethered) {
    await disconnectPhoneInternet();
  } else {
    await requestPhoneInternet();
  }
}

async function requestPhoneInternet() {
  const platform = state.tetherPlatform || "android";
  const dev = state.selectedUsbDevice;
  const serial = dev?.serial || "";

  const btn = byId("requestTetherBtn");
  const requestBanner = byId("tetherRequestBanner");
  const statusBadge = byId("tetherStatusBadge");
  const pollingText = byId("tetherPollingText");
  const iosGuideBox = byId("tetherIosGuideBox");

  if (btn) setButtonLoading(btn, true);
  state.isRequestingTether = true;

  if (statusBadge) {
    statusBadge.textContent = "Connecting...";
    statusBadge.className = "status-badge status-idle";
    statusBadge.style.background = "#3b82f6";
    statusBadge.style.color = "#fff";
  }

  if (platform === "android") {
    if (requestBanner) requestBanner.classList.remove("hidden");
    if (pollingText) pollingText.textContent = "Deploying USB internet bridge & configuring network...";
  } else {
    if (iosGuideBox) iosGuideBox.classList.remove("hidden");
    Toast.info("🍏 On your iPhone: Settings > Personal Hotspot > Turn ON 'Allow Others to Join'.");
  }

  try {
    const res = await fetchJSON("/api/usb/tether/request", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial, platform }),
    }, 25000);

    if (res && res.ok) {
      if (res.is_tethered) {
        state.isTethered = true;
        state.isRequestingTether = false;
        playSuccessChime();
        const successMsg = res.mode === "tetherkit"
          ? "🎉 High-speed Wired Internet active via TetherKit!"
          : "🎉 High-speed mobile internet connected over USB! You can now browse apps.";
        Toast.success(successMsg);
        await refreshTetheringAndDevices();
        runTetherSpeedTest().catch(() => {});
        return;
      }
      if (platform === "android") {
        Toast.info(res.message || "📲 Bridge started! If using TetherKit, turn ON 'USB Tethering' on phone.");
      } else {
        Toast.info("🍏 iPhone detected! Turn ON 'Allow Others to Join' in iPhone Settings > Personal Hotspot.");
      }
    } else {
      Toast.error(res?.error || "Could not connect mobile internet.");
      state.isRequestingTether = false;
      await refreshTetheringAndDevices();
      return;
    }
  } catch (err) {
    Toast.error(err.message || "Failed to communicate with phone.");
    state.isRequestingTether = false;
    await refreshTetheringAndDevices();
    return;
  } finally {
    if (btn) setButtonLoading(btn, false);
  }

  // Poll for connection every 1500ms for up to 30s if not immediately connected
  if (tetherPollInterval) clearInterval(tetherPollInterval);
  let pollAttempts = 0;
  tetherPollInterval = setInterval(async () => {
    pollAttempts++;
    if (pollAttempts > 20) {
      clearInterval(tetherPollInterval);
      tetherPollInterval = null;
      state.isRequestingTether = false;
      await refreshTetheringAndDevices();
      Toast.info("ℹ️ Check that 'USB Tethering' is turned ON on your phone screen.");
      return;
    }

    try {
      const statusRes = await fetchJSON("/api/usb/tether/status", {}, 3000);
      if (statusRes && statusRes.is_tethered) {
        clearInterval(tetherPollInterval);
        tetherPollInterval = null;
        state.isRequestingTether = false;
        playSuccessChime();
        const modeMsg = statusRes.active_interface?.mode === "tetherkit"
          ? "🎉 High-speed Wired Internet active via TetherKit!"
          : "🎉 Mobile internet connected to Mac over high-speed USB!";
        Toast.success(modeMsg);
        await refreshTetheringAndDevices();
        runTetherSpeedTest().catch(() => {});
      }
    } catch (e) {}
  }, 1500);
}

async function openPhoneSettings() {
  const platform = state.tetherPlatform || "android";
  const dev = state.selectedUsbDevice;

  try {
    const res = await fetchJSON("/api/usb/tether/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ serial: dev?.serial || "", platform }),
    });
    if (res && res.ok) {
      if (platform === "android") {
        Toast.info("📱 Opened Tethering Settings on phone! Turn ON 'USB Tethering' (TetherKit ready on Mac).");
      } else {
        Toast.info("🍏 Opened macOS Network Settings. On iPhone, open Settings > Personal Hotspot.");
      }
    } else {
      Toast.error(res?.error || "Failed opening settings.");
    }
  } catch (e) {
    Toast.error("Error communicating with system settings.");
  }
}

async function runTetherSpeedTest() {
  const btn = byId("runSpeedTestBtn");
  const speedBox = byId("tetherSpeedResultBox");
  const speedVal = byId("speedResultVal");
  const speedPing = byId("speedResultPing");
  const speedIface = byId("speedResultInterface");
  const dashSpeedVal = byId("tetherSpeedVal");
  const latencyBadge = byId("tetherLatencyBadge");

  if (btn) setButtonLoading(btn, true);
  if (speedBox) speedBox.classList.remove("hidden");
  if (speedVal) speedVal.textContent = "Testing...";
  if (speedPing) speedPing.textContent = "...";

  try {
    const res = await fetchJSON("/api/usb/tether/speedtest", { method: "POST" }, 12000);
    if (res && res.ok) {
      const mbpsText = `${res.speed_mbps} Mbps`;
      const pingText = `${res.ping_ms} ms`;

      if (speedVal) speedVal.textContent = mbpsText;
      if (speedPing) speedPing.textContent = pingText;
      if (speedIface) speedIface.textContent = state.isTethered ? "Wired USB" : "Live Internet";

      if (dashSpeedVal) dashSpeedVal.textContent = mbpsText;
      if (latencyBadge && res.ping_ms) {
        latencyBadge.textContent = `⚡ Latency: ${res.ping_ms} ms`;
      }
      Toast.success(`⚡ Live Speed: ${res.speed_mbps} Mbps (Ping: ${res.ping_ms} ms)`);
    } else {
      if (speedVal) speedVal.textContent = "-- Mbps";
      if (speedPing) speedPing.textContent = "-- ms";
      Toast.error("Speed test failed. Check internet connection.");
    }
  } catch (err) {
    if (speedVal) speedVal.textContent = "-- Mbps";
    if (speedPing) speedPing.textContent = "-- ms";
    Toast.error("Speed test timed out.");
  } finally {
    if (btn) setButtonLoading(btn, false);
  }
}

async function optimizeNetworkSpeed() {
  const btn = byId("optimizeNetworkBtn");
  if (btn) setButtonLoading(btn, true);
  try {
    const res = await fetchJSON("/api/network/optimize", { method: "POST" }, 8000);
    if (res && res.ok) {
      if (res.ttl_65_applied) {
        Toast.success("🚀 5G Carrier throttle bypassed (TTL 65) & high-speed network buffers active!");
      } else {
        Toast.info("⚡ Phone 5G buffers tuned! For full carrier bypass on Mac, run in Terminal: sudo ./optimize_network.sh", 6000);
      }
    } else {
      Toast.error("Network optimization failed.");
    }
  } catch (e) {
    Toast.error("Optimization error: " + e.message);
  } finally {
    if (btn) setButtonLoading(btn, false);
  }
}

// =============================================================================
// FlashDrop RAG & AI Chat Controller (Powered by Google Gemini)
// =============================================================================
// FlashDrop RAG & AI Chat Controller (Powered by Google Gemini)
// =============================================================================
const ragState = {
  activeFileId: null,
  activeFilename: null,
  activeFiles: [], // Array of { fileId: string, filename: string }
  isConfigured: false,
  model: "gemini-3.5-flash-lite",
  indexedFiles: new Map(),
};

async function checkRagStatus() {
  try {
    const res = await fetchJSON("/api/rag/status", { method: "GET" }, 5000);
    if (res && res.ok && res.status) {
      ragState.isConfigured = res.status.configured;
      ragState.model = res.status.model || "gemini-3.5-flash-lite";

      ragState.indexedFiles.clear();
      (res.status.indexed_files || []).forEach((f) => {
        ragState.indexedFiles.set(f.file_id, f);
        if (f.filename) ragState.indexedFiles.set(f.filename, f);
      });

      const keyStatusBadge = byId("aiKeyStatusBadge");
      const configSection = byId("aiConfigSection");
      const modelSelect = byId("aiModelSelect");
      if (modelSelect) modelSelect.value = ragState.model;

      if (keyStatusBadge) {
        if (ragState.isConfigured) {
          keyStatusBadge.className = "status-badge status-active";
          keyStatusBadge.textContent = `🟢 Key Active (${res.status.masked_api_key})`;
        } else {
          keyStatusBadge.className = "status-badge status-idle";
          keyStatusBadge.textContent = "⚠️ Key Needed";
          if (configSection) configSection.classList.remove("hidden");
        }
      }
    }
  } catch (e) {
    console.warn("Failed to check RAG status:", e);
  }
}

async function saveRagConfig() {
  const keyInput = byId("aiApiKeyInput");
  const modelSelect = byId("aiModelSelect");
  const saveBtn = byId("aiSaveConfigBtn");

  const apiKey = (keyInput ? keyInput.value : "").trim();
  const model = modelSelect ? modelSelect.value : "gemini-3.5-flash-lite";

  if (!apiKey && !ragState.isConfigured) {
    Toast.error("Please enter a valid Google Gemini API key.");
    return;
  }

  if (saveBtn) setButtonLoading(saveBtn, true);
  try {
    const res = await fetchJSON("/api/rag/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: apiKey, model: model }),
    });

    if (res && res.ok) {
      Toast.success("Gemini configuration saved!");
      if (keyInput) keyInput.value = "";
      await checkRagStatus();
      const configSection = byId("aiConfigSection");
      if (configSection) configSection.classList.add("hidden");
    } else {
      Toast.error((res && res.error) || "Failed to save configuration.");
    }
  } catch (e) {
    Toast.error("Failed to connect to backend for RAG config.");
  } finally {
    if (saveBtn) setButtonLoading(saveBtn, false);
  }
}

function updateAiDocBanner() {
  const nameEl = byId("aiActiveDocName");
  const statusEl = byId("aiDocStatusText");
  const indexBtn = byId("aiIndexCurrentDocBtn");
  const clearBtn = byId("aiClearCurrentDocIndexBtn");
  const clearAllBtn = byId("aiClearAllDocsBtn");

  if (!ragState.activeFiles || ragState.activeFiles.length === 0) {
    if (nameEl) nameEl.textContent = "All Indexed Documents";
    const count = Math.floor(ragState.indexedFiles.size / 2);
    if (statusEl) {
      statusEl.textContent = count > 0 ? `Querying across ${count} indexed document(s).` : "No documents indexed yet.";
    }
    if (indexBtn) indexBtn.style.display = "none";
    if (clearBtn) clearBtn.style.display = "none";
    if (clearAllBtn) clearAllBtn.style.display = count > 0 ? "inline-flex" : "none";
    return;
  }

  if (clearAllBtn) clearAllBtn.style.display = "none";

  if (ragState.activeFiles.length === 1) {
    const f = ragState.activeFiles[0];
    const isIndexed = ragState.indexedFiles.has(f.fileId) || ragState.indexedFiles.has(f.filename);
    if (nameEl) {
      nameEl.textContent = f.filename || "Active Document";
      nameEl.title = f.filename || "";
    }

    if (isIndexed) {
      const meta = ragState.indexedFiles.get(f.fileId) || ragState.indexedFiles.get(f.filename);
      const chunkInfo = meta && meta.chunks ? ` (${meta.chunks} chunks indexed)` : "";
      if (statusEl) statusEl.textContent = `Ready for questions${chunkInfo}.`;
      if (indexBtn) indexBtn.style.display = "none";
      if (clearBtn) {
        clearBtn.style.display = "inline-flex";
        clearBtn.textContent = "Remove Index";
      }
    } else {
      if (statusEl) statusEl.textContent = "Not indexed yet. Click 'Index Document' to prepare it for AI chat.";
      if (indexBtn) {
        indexBtn.style.display = "inline-flex";
        indexBtn.disabled = false;
        indexBtn.textContent = "⚡ Index Document";
      }
      if (clearBtn) clearBtn.style.display = "none";
    }
    return;
  }

  // Multiple files selected
  const count = ragState.activeFiles.length;
  const unindexed = ragState.activeFiles.filter(
    (f) => !ragState.indexedFiles.has(f.fileId) && !ragState.indexedFiles.has(f.filename)
  );
  const indexedCount = count - unindexed.length;

  if (nameEl) {
    nameEl.textContent = `📚 ${count} Selected Files: ${ragState.activeFiles.map((f) => f.filename).join(", ")}`;
    nameEl.title = ragState.activeFiles.map((f) => f.filename).join(", ");
  }

  if (unindexed.length === 0) {
    if (statusEl) statusEl.textContent = `All ${count} selected documents indexed & ready for questions across them.`;
    if (indexBtn) indexBtn.style.display = "none";
    if (clearBtn) {
      clearBtn.style.display = "inline-flex";
      clearBtn.textContent = "Remove Indices";
    }
  } else {
    if (statusEl) {
      statusEl.textContent = `${indexedCount} of ${count} documents indexed. Click 'Index All' to index remaining ${unindexed.length}.`;
    }
    if (indexBtn) {
      indexBtn.style.display = "inline-flex";
      indexBtn.disabled = false;
      indexBtn.textContent = `⚡ Index All (${unindexed.length})`;
    }
    if (clearBtn) {
      clearBtn.style.display = indexedCount > 0 ? "inline-flex" : "none";
      clearBtn.textContent = "Remove Indices";
    }
  }
}

function resetAiChatHistory(docName = null) {
  const chatContainer = byId("aiChatMessages");
  if (!chatContainer) return;

  const greeting = docName
    ? `👋 <strong>FlashDrop AI session started fresh.</strong><br>Active document: <strong>${escapeHtml(docName)}</strong>.<br>No previous user history is carried over. Ask any question about this document below!`
    : `👋 <strong>Hello! I am your FlashDrop AI Assistant.</strong><br>Every session starts completely fresh with zero retained user history. Select any file from Inbox or Outbox to analyze it, or ask a question below!`;

  chatContainer.innerHTML = `
    <div class="ai-message assistant-message">
      <div class="ai-message-bubble">
        ${greeting}
      </div>
    </div>
  `;
}

async function startNewAiSession() {
  ragState.activeFiles = [];
  ragState.activeFileId = null;
  ragState.activeFilename = null;
  ragState.isQueryRunning = false;

  try {
    await fetchJSON("/api/rag/file/all", { method: "DELETE" });
    ragState.indexedFiles.clear();
  } catch (e) {
    console.warn("Failed to clear backend memory:", e);
  }

  resetAiChatHistory();
  const input = byId("aiQueryInput");
  if (input) {
    input.value = "";
    input.style.height = "auto";
    input.focus();
  }

  updateAiDocBanner();
  Toast.success("✨ Started fresh session! All previous user context and document memory cleared.");
}

function openAiChatForFile(fileId, filename) {
  ragState.activeFileId = fileId;
  ragState.activeFilename = filename;
  ragState.activeFiles = [{ fileId: fileId, filename: filename }];

  const modal = byId("aiChatModal");
  if (modal) modal.classList.remove("hidden");

  // Fresh session: wipe any old chat messages from previous files/sessions
  resetAiChatHistory(filename);

  updateAiDocBanner();
  checkRagStatus().then(() => {
    updateAiDocBanner();
    const isIndexed = ragState.indexedFiles.has(ragState.activeFileId) || ragState.indexedFiles.has(ragState.activeFilename);
    if (!isIndexed && ragState.isConfigured) {
      indexCurrentDocument();
    }
  });

  setTimeout(() => {
    const input = byId("aiQueryInput");
    if (input) {
      input.value = "";
      input.focus();
    }
  }, 100);
}

function openAiChatModal() {
  const modal = byId("aiChatModal");
  if (modal) modal.classList.remove("hidden");

  // Collect all selected files across Inbox first, or Outbox
  const selectedList = [];

  if (state.selectedInbox && state.selectedInbox.size > 0) {
    const names = Array.from(state.selectedInbox);
    names.forEach((name) => {
      const match = (state.inboxFiles || []).find((f) => f.name === name);
      selectedList.push({
        fileId: (match && match.file_id) ? match.file_id : name,
        filename: name,
      });
    });
  } else if (state.selected && state.selected.size > 0) {
    const fids = Array.from(state.selected);
    fids.forEach((fid) => {
      const match = (state.outbox || []).find((f) => f.file_id === fid);
      selectedList.push({
        fileId: fid,
        filename: match ? match.name : fid,
      });
    });
  }

  if (selectedList.length > 0) {
    ragState.activeFiles = selectedList;
    if (selectedList.length === 1) {
      ragState.activeFileId = selectedList[0].fileId;
      ragState.activeFilename = selectedList[0].filename;
    } else {
      ragState.activeFileId = selectedList.map((f) => f.fileId).join(",");
      ragState.activeFilename = `${selectedList.length} Selected Files: ${selectedList.map((f) => f.filename).join(", ")}`;
    }
    resetAiChatHistory(ragState.activeFilename);
  } else {
    ragState.activeFiles = [];
    ragState.activeFileId = null;
    ragState.activeFilename = null;
    resetAiChatHistory();
  }

  updateAiDocBanner();
  checkRagStatus().then(() => {
    updateAiDocBanner();
    if (ragState.activeFiles && ragState.activeFiles.length > 0 && ragState.isConfigured) {
      const hasUnindexed = ragState.activeFiles.some(
        (f) => !ragState.indexedFiles.has(f.fileId) && !ragState.indexedFiles.has(f.filename)
      );
      if (hasUnindexed) {
        indexCurrentDocument();
      }
    }
  });

  setTimeout(() => {
    const input = byId("aiQueryInput");
    if (input) {
      input.value = "";
      input.focus();
    }
  }, 100);
}

function closeAiChatModal() {
  const modal = byId("aiChatModal");
  if (modal) modal.classList.add("hidden");
  const input = byId("aiQueryInput");
  if (input) {
    input.value = "";
    input.style.height = "auto";
  }
  ragState.isQueryRunning = false;
  // Always clean chat messages so no user history is retained when closing
  resetAiChatHistory();
}

async function indexCurrentDocument() {
  if (!ragState.activeFiles || ragState.activeFiles.length === 0) return;
  if (!ragState.isConfigured) {
    const configSection = byId("aiConfigSection");
    if (configSection) configSection.classList.remove("hidden");
    Toast.error("Please enter and save your Gemini API key first.");
    return;
  }

  const unindexed = ragState.activeFiles.filter(
    (f) => !ragState.indexedFiles.has(f.fileId) && !ragState.indexedFiles.has(f.filename)
  );
  const targets = unindexed.length > 0 ? unindexed : ragState.activeFiles;

  const indexBtn = byId("aiIndexCurrentDocBtn");
  if (indexBtn) {
    indexBtn.disabled = true;
    indexBtn.textContent = "⏳ Indexing...";
  }

  const statusEl = byId("aiDocStatusText");
  if (statusEl) {
    statusEl.textContent = `⏳ Indexing ${targets.length} document(s) with Gemini...`;
  }

  try {
    const fileIds = targets.map((f) => f.fileId);
    const res = await fetchJSON(
      "/api/rag/index",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          file_ids: fileIds,
        }),
      },
      120000
    );

    if (res && res.ok) {
      const totalIndexed = res.results ? res.results.length : 1;
      Toast.success(`Indexed ${totalIndexed} document(s)!`);
      appendAiChatMessage(
        "assistant",
        `📚 **${totalIndexed} document(s)** successfully indexed:\n${targets.map((f) => `• ${f.filename}`).join("\n")}\n\nYou can now ask questions across all of them!`
      );
      await checkRagStatus();
      updateAiDocBanner();
    } else {
      Toast.error((res && res.error) || "Failed to index documents.");
      if (indexBtn) {
        indexBtn.disabled = false;
        indexBtn.textContent = targets.length > 1 ? `⚡ Index All (${targets.length})` : "⚡ Index Document";
      }
    }
  } catch (e) {
    Toast.error("Indexing request failed or timed out: " + e.message);
    if (indexBtn) {
      indexBtn.disabled = false;
      indexBtn.textContent = targets.length > 1 ? `⚡ Index All (${targets.length})` : "⚡ Index Document";
    }
  }
}

async function clearCurrentDocumentIndex() {
  if (!ragState.activeFiles || ragState.activeFiles.length === 0) return;
  try {
    const ids = ragState.activeFiles.map((f) => f.fileId).join(",");
    const res = await fetchJSON(`/api/rag/file/${encodeURIComponent(ids)}`, {
      method: "DELETE",
    });
    if (res && res.ok) {
      Toast.info("Index cleared for selected document(s).");
      ragState.activeFiles.forEach((f) => {
        ragState.indexedFiles.delete(f.fileId);
        ragState.indexedFiles.delete(f.filename);
      });
      updateAiDocBanner();
    }
  } catch (e) {
    Toast.error("Failed to delete index: " + e.message);
  }
}

async function clearAllAiMemory() {
  try {
    const res = await fetchJSON("/api/rag/file/all", {
      method: "DELETE",
    });
    ragState.indexedFiles.clear();
    ragState.activeFiles = [];
    ragState.activeFileId = null;
    ragState.activeFilename = null;
    ragState.isQueryRunning = false;

    const chatContainer = byId("aiChatMessages");
    if (chatContainer) {
      chatContainer.innerHTML = `
        <div class="ai-message assistant-message">
          <div class="ai-message-bubble">
            👋 <strong>FlashDrop AI memory cleared!</strong><br>
            All previous document indexes and user histories have been wiped. Every new session starts fresh with zero retained context.
          </div>
        </div>
      `;
    }
    const input = byId("aiQueryInput");
    if (input) {
      input.value = "";
      input.style.height = "auto";
    }
    updateAiDocBanner();
    Toast.success("🧹 All previous tasks and AI document memory wiped clean.");
  } catch (e) {
    Toast.error("Failed to clear AI memory: " + e.message);
  }
}

function escapeHtml(text) {
  const map = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" };
  return String(text).replace(/[&<>"']/g, (m) => map[m]);
}

function formatMarkdownBasic(text) {
  let esc = escapeHtml(text);
  esc = esc.replace(/\*\*(.*?)\*\*/g, "<strong>$1</strong>");
  esc = esc.replace(/\*(.*?)\*/g, "<em>$1</em>");
  esc = esc.replace(
    /`([^`]+)`/g,
    '<code style="background: rgba(255,255,255,0.1); padding: 1px 4px; border-radius: 4px; font-size: 0.85em;">$1</code>'
  );
  esc = esc.replace(/\n/g, "<br>");
  return esc;
}

function appendAiChatMessage(sender, text, sources = [], matchedDocs = []) {
  const container = byId("aiChatMessages");
  if (!container) return;

  const msgDiv = document.createElement("div");
  msgDiv.className = `ai-message ${sender === "user" ? "user-message" : "assistant-message"}`;

  const bubble = document.createElement("div");
  bubble.className = "ai-message-bubble";
  bubble.innerHTML = formatMarkdownBasic(text);

  // If there are matched documents or sources, provide prominent 1-click Download buttons
  const uniqueMatched = Array.from(new Set([
    ...(matchedDocs || []),
    ...((sources || []).map((s) => s.filename).filter(Boolean)),
  ])).filter(Boolean);

  if (uniqueMatched.length > 0 && sender !== "user") {
    const actionsWrap = document.createElement("div");
    actionsWrap.className = "ai-doc-downloads";
    actionsWrap.style.cssText = "display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; padding-top: 8px; border-top: 1px solid rgba(255,255,255,0.1);";

    uniqueMatched.forEach((dname) => {
      const dlLink = document.createElement("a");
      dlLink.href = `/download/${encodeURIComponent(dname)}`;
      dlLink.download = dname;
      dlLink.style.cssText = "display: inline-flex; align-items: center; gap: 6px; font-size: 0.82rem; padding: 5px 12px; border-radius: 6px; text-decoration: none; color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.4); background: rgba(56, 189, 248, 0.08); font-weight: 500; cursor: pointer;";
      dlLink.innerHTML = `<span>⬇️ Download <strong>${escapeHtml(dname)}</strong></span>`;
      actionsWrap.appendChild(dlLink);
    });
    bubble.appendChild(actionsWrap);
  }

  if (sources && sources.length > 0) {
    const citeWrap = document.createElement("div");
    citeWrap.className = "ai-citations-wrap";

    sources.forEach((s) => {
      const chip = document.createElement("a");
      chip.className = "ai-source-chip";
      const pageInfo = s.page ? `p. ${s.page}` : `chunk #${s.chunk_index + 1}`;
      chip.title = `${s.filename} (${pageInfo}):\n"${s.snippet}"\nClick to download file`;
      chip.href = `/download/${encodeURIComponent(s.filename)}`;
      chip.download = s.filename;
      chip.style.textDecoration = "none";
      chip.innerHTML = `📄 <strong>${escapeHtml(s.filename)}</strong> (${pageInfo}) ⬇️`;
      citeWrap.appendChild(chip);
    });
    bubble.appendChild(citeWrap);
  }

  msgDiv.appendChild(bubble);
  container.appendChild(msgDiv);
  container.scrollTop = container.scrollHeight;
  return msgDiv;
}

async function sendAiQuery() {
  const input = byId("aiQueryInput");
  const sendBtn = byId("aiSendQueryBtn");
  if (!input) return;

  const question = input.value.trim();
  if (!question) return;

  if (ragState.isQueryRunning) {
    return;
  }

  if (!ragState.isConfigured) {
    const configSection = byId("aiConfigSection");
    if (configSection) configSection.classList.remove("hidden");
    Toast.error("Please configure your Gemini API Key first.");
    return;
  }

  ragState.isQueryRunning = true;
  input.value = "";
  input.style.height = "auto";

  appendAiChatMessage("user", question);

  let targetLabel = "document context";
  if (ragState.activeFiles && ragState.activeFiles.length > 1) {
    targetLabel = `${ragState.activeFiles.length} selected documents (${ragState.activeFiles.map((f) => f.filename).join(", ")})`;
  } else if (ragState.activeFilename) {
    targetLabel = `"${ragState.activeFilename}"`;
  }

  const loadingMsg = appendAiChatMessage("assistant", `⚡ *FlashDrop AI is analyzing ${targetLabel}...*`);

  if (sendBtn) {
    sendBtn.disabled = true;
    sendBtn.style.opacity = "0.5";
  }

  try {
    const fileIds = ragState.activeFiles && ragState.activeFiles.length > 0
      ? ragState.activeFiles.map((f) => f.fileId)
      : (ragState.activeFileId ? [ragState.activeFileId] : []);

    const res = await fetchJSON(
      "/api/rag/ask",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question: question,
          file_ids: fileIds,
          file_id: ragState.activeFiles && ragState.activeFiles.length === 1 ? ragState.activeFiles[0].fileId : null,
        }),
      },
      60000
    );

    if (loadingMsg) {
      loadingMsg.remove();
    }

    if (res && res.ok) {
      appendAiChatMessage("assistant", res.answer, res.sources || [], res.matched_documents || []);
      checkRagStatus().then(() => updateAiDocBanner());
    } else {
      appendAiChatMessage("assistant", `❌ Error: ${(res && res.error) || "Could not retrieve answer."}`);
    }
  } catch (e) {
    if (loadingMsg) {
      loadingMsg.remove();
    }
    appendAiChatMessage("assistant", `❌ Request failed: ${e.message}`);
  } finally {
    ragState.isQueryRunning = false;
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.style.opacity = "1";
    }
  }
}

window.addEventListener("DOMContentLoaded", () => {

  configureDropzone();
  configureCopyButton();
  configureThemeToggle();

  setupGalleryDragSelect("outboxList", "outbox");
  setupGalleryDragSelect("inboxList", "inbox");
  setupGalleryDragSelect("androidFilesList", "android");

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

  const generateTestFileBtn = byId("generateTestFileBtn");
  if (generateTestFileBtn) generateTestFileBtn.addEventListener("click", handleGenerateTestFile);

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

  // Keyboard Shortcuts Modal handling
  const shortcutsBtn = byId("shortcutsBtn");
  const floatingShortcutsBtn = byId("floatingShortcutsBtn");
  const closeShortcutsModalBtn = byId("closeShortcutsModal");
  const shortcutsModal = byId("shortcutsModal");

  if (shortcutsBtn) shortcutsBtn.addEventListener("click", openShortcutsModal);
  if (floatingShortcutsBtn) floatingShortcutsBtn.addEventListener("click", openShortcutsModal);

  if (closeShortcutsModalBtn && shortcutsModal) {
    closeShortcutsModalBtn.addEventListener("click", closeShortcutsModal);
    shortcutsModal.addEventListener("click", (e) => {
      if (e.target === shortcutsModal) closeShortcutsModal();
    });
  }

  // FlashDrop AI / RAG Chat Modal handling
  const openAiChatBtn = byId("openAiChatBtn");
  const openAiChatInboxBtn = byId("openAiChatInboxBtn");
  const openAiChatOutboxBtn = byId("openAiChatOutboxBtn");
  const closeAiChatModalBtn = byId("closeAiChatModal");
  const aiChatModal = byId("aiChatModal");
  const aiToggleConfigBtn = byId("aiToggleConfigBtn");
  const aiSaveConfigBtn = byId("aiSaveConfigBtn");
  const aiIndexCurrentDocBtn = byId("aiIndexCurrentDocBtn");
  const aiClearCurrentDocIndexBtn = byId("aiClearCurrentDocIndexBtn");
  const aiSendQueryBtn = byId("aiSendQueryBtn");
  const aiQueryInput = byId("aiQueryInput");

  if (openAiChatBtn) openAiChatBtn.addEventListener("click", openAiChatModal);
  if (openAiChatInboxBtn) openAiChatInboxBtn.addEventListener("click", openAiChatModal);
  if (openAiChatOutboxBtn) openAiChatOutboxBtn.addEventListener("click", openAiChatModal);

  if (closeAiChatModalBtn && aiChatModal) {
    closeAiChatModalBtn.addEventListener("click", closeAiChatModal);
    aiChatModal.addEventListener("click", (e) => {
      if (e.target === aiChatModal) closeAiChatModal();
    });
  }

  if (aiToggleConfigBtn) {
    aiToggleConfigBtn.addEventListener("click", () => {
      const configSection = byId("aiConfigSection");
      if (configSection) configSection.classList.toggle("hidden");
    });
  }

  if (aiSaveConfigBtn) aiSaveConfigBtn.addEventListener("click", saveRagConfig);
  if (aiIndexCurrentDocBtn) aiIndexCurrentDocBtn.addEventListener("click", indexCurrentDocument);
  if (aiClearCurrentDocIndexBtn) aiClearCurrentDocIndexBtn.addEventListener("click", clearCurrentDocumentIndex);
  const aiNewSessionBtn = byId("aiNewSessionBtn");
  if (aiNewSessionBtn) aiNewSessionBtn.addEventListener("click", startNewAiSession);
  const aiClearAllMemoryBtn = byId("aiClearAllMemoryBtn");
  if (aiClearAllMemoryBtn) aiClearAllMemoryBtn.addEventListener("click", clearAllAiMemory);
  const aiClearAllDocsBtn = byId("aiClearAllDocsBtn");
  if (aiClearAllDocsBtn) aiClearAllDocsBtn.addEventListener("click", clearAllAiMemory);
  if (aiSendQueryBtn) aiSendQueryBtn.addEventListener("click", sendAiQuery);

  if (aiQueryInput) {
    aiQueryInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (!ragState.isQueryRunning) {
          sendAiQuery();
        }
      }
    });
    aiQueryInput.addEventListener("input", () => {
      aiQueryInput.style.height = "auto";
      aiQueryInput.style.height = Math.min(aiQueryInput.scrollHeight, 120) + "px";
    });
  }

  // Check RAG status on page load
  checkRagStatus();

  // Global Keyboard Shortcuts
  document.addEventListener("keydown", handleGlobalShortcuts);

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

  // Connection Mode Tabs (Wi-Fi vs USB Cable)
  const modeTabWifi = byId("modeTabWifi");
  const modeTabUsb = byId("modeTabUsb");
  if (modeTabWifi) modeTabWifi.addEventListener("click", () => switchConnectionMode("wifi"));
  if (modeTabUsb) modeTabUsb.addEventListener("click", () => switchConnectionMode("usb"));

  // USB Device Scanning & Controls
  const scanUsbDevicesBtn = byId("scanUsbDevicesBtn");
  if (scanUsbDevicesBtn) scanUsbDevicesBtn.addEventListener("click", () => scanUsbDevices(true));

  const scanUsbNowBtn = byId("scanUsbNowBtn");
  if (scanUsbNowBtn) scanUsbNowBtn.addEventListener("click", () => scanUsbDevices(true));

  const usbDeviceSelect = byId("usbDeviceSelect");
  if (usbDeviceSelect) {
    usbDeviceSelect.addEventListener("change", (e) => {
      selectUsbDevice(e.target.value);
    });
  }

  // Quick target folder chips for Android
  document.querySelectorAll(".target-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const dir = chip.getAttribute("data-dir");
      const targetInput = byId("androidTargetDir");
      if (targetInput && dir) {
        targetInput.value = dir;
        Toast.info(`Target folder set to ${dir}`);
      }
    });
  });

  // Quick target folder chips for iPhone
  document.querySelectorAll(".ios-target-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const dir = chip.getAttribute("data-dir");
      const targetInput = byId("iosTargetDir");
      if (targetInput && dir) {
        targetInput.value = dir;
        Toast.info(`iPhone target folder set to ${dir}`);
      }
    });
  });

  const pickIosAppTargetBtn = byId("pickIosAppTargetBtn");
  if (pickIosAppTargetBtn) {
    pickIosAppTargetBtn.addEventListener("click", () => openIosFilesModal("/Apps"));
  }

  // Android USB Action Buttons
  const sendToAndroidUsbBtn = byId("sendToAndroidUsbBtn");
  if (sendToAndroidUsbBtn) sendToAndroidUsbBtn.addEventListener("click", sendSelectedToAndroid);

  const openAndroidFilesBtn = byId("openAndroidFilesBtn");
  if (openAndroidFilesBtn) openAndroidFilesBtn.addEventListener("click", openAndroidFilesModal);

  const enableReverseTunnelBtn = byId("enableReverseTunnelBtn");
  if (enableReverseTunnelBtn) enableReverseTunnelBtn.addEventListener("click", enableUsbReverseTunnel);

  // iPhone USB Action Buttons
  const sendToIosUsbBtn = byId("sendToIosUsbBtn");
  if (sendToIosUsbBtn) sendToIosUsbBtn.addEventListener("click", sendSelectedToIos);

  const openIosFilesBtn = byId("openIosFilesBtn");
  if (openIosFilesBtn) openIosFilesBtn.addEventListener("click", () => openIosFilesModal());

  const revealIosFinderBtn = byId("revealIosFinderBtn");
  if (revealIosFinderBtn) revealIosFinderBtn.addEventListener("click", revealSelectedInFinderForIos);

  const copyIosUrlBtn = byId("copyIosUrlBtn");
  if (copyIosUrlBtn) {
    copyIosUrlBtn.addEventListener("click", () => {
      const urlText = byId("iosDirectUrl")?.textContent?.trim() || "";
      if (urlText) window.copyToClipboard(urlText, "📋 iPhone USB URL Copied!");
    });
  }

  const qrIosUrlBtn = byId("qrIosUrlBtn");
  if (qrIosUrlBtn) {
    qrIosUrlBtn.addEventListener("click", () => {
      const urlText = byId("iosDirectUrl")?.textContent?.trim() || "";
      if (urlText) {
        const qrUrlText = byId("qrUrlText");
        if (qrUrlText) qrUrlText.textContent = urlText;
        const qrCanvas = byId("qrCanvas");
        const qrModal = byId("qrModal");
        if (qrCanvas && window.QRCode) {
          qrCanvas.innerHTML = "";
          QRCode.toCanvas(urlText, { width: 260, margin: 2 }, (err, cvs) => {
            if (!err && cvs) qrCanvas.appendChild(cvs);
          });
        }
        if (qrModal) qrModal.classList.remove("hidden");
      }
    });
  }

  const openIosWebShareQrBtn = byId("openIosWebShareQrBtn");
  if (openIosWebShareQrBtn) {
    openIosWebShareQrBtn.addEventListener("click", () => {
      const pill = byId("iosNetworkPill");
      const usbUrl = byId("iosDirectUrl")?.textContent?.trim();
      if (pill && !pill.classList.contains("hidden") && usbUrl && qrIosUrlBtn) {
        qrIosUrlBtn.click();
      } else {
        byId("openQrBtn")?.click();
      }
    });
  }

  // Any-to-Any Wi-Fi / Browser Device Connection controls
  const scanWifiDevicesBtn = byId("scanWifiDevicesBtn");
  if (scanWifiDevicesBtn) {
    scanWifiDevicesBtn.addEventListener("click", () => checkDetectedClients(true));
  }

  const wifiQuickQrBtn = byId("wifiQuickQrBtn");
  if (wifiQuickQrBtn) {
    wifiQuickQrBtn.addEventListener("click", () => byId("openQrBtn")?.click());
  }

  const disconnectPeerBtn = byId("disconnectPeerBtn");
  if (disconnectPeerBtn) {
    disconnectPeerBtn.addEventListener("click", disconnectPeer);
  }

  const directSendFileInput = byId("directSendFileInput");
  if (directSendFileInput) {
    directSendFileInput.addEventListener("change", (e) => {
      if (e.target.files && e.target.files.length > 0) {
        sendFilesDirectlyFromDevice(e.target.files);
        e.target.value = "";
      }
    });
  }

  const quickSendToPeerBtn = byId("quickSendToPeerBtn");
  if (quickSendToPeerBtn) {
    quickSendToPeerBtn.addEventListener("click", () => {
      const selectedItems = state.outbox.filter((item) => state.selected.has(item.file_id));
      if (selectedItems.length > 0) {
        sendFiles();
      } else {
        byId("directSendFileInput")?.click();
      }
    });
  }

  const requestFilesFromPeerBtn = byId("requestFilesFromPeerBtn");
  if (requestFilesFromPeerBtn) {
    requestFilesFromPeerBtn.addEventListener("click", async () => {
      if (!state.peerIp && !state.connectedPeerId) return;
      setButtonLoading(requestFilesFromPeerBtn, true);
      try {
        const res = await fetchJSON("/api/peer/request-from-client", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            target_client_id: state.connectedPeerId,
            target_ip: state.peerIp,
          }),
        });
        if (res.ok) {
          Toast.success(`📲 File request sent to ${state.connectedPeerLabel}! Tap 'Choose & Send Files' on that device.`);
        } else {
          Toast.error(res.error || "Could not send file request.");
        }
      } catch (err) {
        Toast.error(`Request failed: ${err.message}`);
      } finally {
        setButtonLoading(requestFilesFromPeerBtn, false);
      }
    });
  }

  const saveAllIncomingWebBtn = byId("saveAllIncomingWebBtn");
  if (saveAllIncomingWebBtn) {
    saveAllIncomingWebBtn.addEventListener("click", () => {
      const files = [];
      (state.pendingDeliveries || []).forEach((d) => {
        (d.files || []).forEach((f) => files.push(f));
      });
      files.forEach((f, idx) => {
        setTimeout(() => {
          triggerDownload(f.download_url, f.name);
        }, idx * 250);
      });
      if (files.length) {
        Toast.success(`⬇️ Downloading ${files.length} file(s)...`);
      }
    });
  }

  const dismissIncomingWebBtn = byId("dismissIncomingWebBtn");
  if (dismissIncomingWebBtn) {
    dismissIncomingWebBtn.addEventListener("click", async () => {
      const ids = (state.pendingDeliveries || []).map((d) => d.delivery_id);
      for (const did of ids) {
        await fetchJSON("/api/peer/ack", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ client_id: state.webClientId, delivery_id: did }),
        }).catch(() => {});
      }
      renderIncomingDeliveries([]);
    });
  }

  const fulfillFileRequestBtn = byId("fulfillFileRequestBtn");
  if (fulfillFileRequestBtn) {
    fulfillFileRequestBtn.addEventListener("click", async () => {
      if (!state.connectedPeerType && state.localIp) {
        state.peerIp = state.localIp;
        state.connectedPeerType = "mac_host";
        state.connectedPeerId = "mac_host";
        state.connectedPeerLabel = `${state.hostName || "Mac"} (Mac Host)`;
        updateConnectionStatus(true, state.localIp);
      }
      byId("directSendFileInput")?.click();
      const ids = (state.pendingFileRequests || []).map((r) => r.request_id);
      for (const rid of ids) {
        await fetchJSON("/api/peer/ack", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ client_id: state.webClientId, request_id: rid }),
        }).catch(() => {});
      }
      renderFileRequests([]);
    });
  }

  const dismissFileRequestBtn = byId("dismissFileRequestBtn");
  if (dismissFileRequestBtn) {
    dismissFileRequestBtn.addEventListener("click", async () => {
      const ids = (state.pendingFileRequests || []).map((r) => r.request_id);
      for (const rid of ids) {
        await fetchJSON("/api/peer/ack", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ client_id: state.webClientId, request_id: rid }),
        }).catch(() => {});
      }
      renderFileRequests([]);
    });
  }

  // Android Files Browser Modal controls
  const closeAndroidFilesModalBtn = byId("closeAndroidFilesModal");
  const androidFilesModal = byId("androidFilesModal");
  if (closeAndroidFilesModalBtn && androidFilesModal) {
    closeAndroidFilesModalBtn.addEventListener("click", closeAndroidFilesModal);
    androidFilesModal.addEventListener("click", (e) => {
      if (e.target === androidFilesModal) closeAndroidFilesModal();
    });
  }

  const androidRefreshPathBtn = byId("androidRefreshPathBtn");
  if (androidRefreshPathBtn) {
    androidRefreshPathBtn.addEventListener("click", () => {
      const fallback = state.remoteBrowserPlatform === "ios" ? "/DCIM" : "/sdcard";
      const path = byId("androidPathInput")?.value?.trim() || fallback;
      loadAndroidRemoteDirectory(path);
    });
  }

  const androidPathInput = byId("androidPathInput");
  if (androidPathInput) {
    androidPathInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const fallback = state.remoteBrowserPlatform === "ios" ? "/DCIM" : "/sdcard";
        const path = androidPathInput.value.trim() || fallback;
        loadAndroidRemoteDirectory(path);
      }
    });
  }

  const androidGoUpBtn = byId("androidGoUpBtn");
  if (androidGoUpBtn) {
    androidGoUpBtn.addEventListener("click", () => {
      const fallback = state.remoteBrowserPlatform === "ios" ? "/" : "/sdcard";
      const parent = state.androidParentPath || fallback;
      loadAndroidRemoteDirectory(parent);
    });
  }

  const androidSetTargetBtn = byId("androidSetTargetBtn");
  if (androidSetTargetBtn) {
    androidSetTargetBtn.addEventListener("click", () => {
      if (state.remoteBrowserPlatform === "ios") {
        const cur = state.currentIosRemotePath || "/Downloads";
        if (cur === "/Apps" || cur.startsWith("/DCIM")) {
          Toast.info("Open a specific App folder under /Apps (or /Downloads) to set it as the send target.");
          return;
        }
        const iosTargetInput = byId("iosTargetDir");
        if (iosTargetInput) {
          iosTargetInput.value = cur;
          Toast.success(`iPhone send target set to ${cur}`);
        }
        return;
      }
      const cur = state.currentAndroidRemotePath || "/sdcard";
      const targetInput = byId("androidTargetDir");
      if (targetInput) {
        targetInput.value = cur;
        Toast.success(`Target send destination set to ${cur}`);
      }
    });
  }

  document.querySelectorAll(".quick-path-chips .path-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const p = chip.getAttribute("data-path");
      const pathInput = byId("androidPathInput");
      if (pathInput && p) {
        pathInput.value = p;
        loadAndroidRemoteDirectory(p);
      }
    });
  });

  const androidSelectAllBtn = byId("androidSelectAllBtn");
  if (androidSelectAllBtn) {
    androidSelectAllBtn.addEventListener("click", () => {
      const files = state.androidRemoteItems.filter((i) => !i.is_dir);
      if (state.selectedAndroidRemoteFiles.size < files.length) {
        files.forEach((f) => state.selectedAndroidRemoteFiles.add(f.path));
        androidSelectAllBtn.textContent = "Clear Selection";
      } else {
        state.selectedAndroidRemoteFiles.clear();
        androidSelectAllBtn.textContent = "Select All";
      }
      renderAndroidRemoteFiles(state.androidRemoteItems);
      updateAndroidSelectedCount();
    });
  }

  const androidPullBtn = byId("androidPullBtn");
  if (androidPullBtn) androidPullBtn.addEventListener("click", pullSelectedAndroidFiles);

  // Wired USB Tethering Card Event Listeners
  const requestTetherBtn = byId("requestTetherBtn");
  if (requestTetherBtn) requestTetherBtn.addEventListener("click", handleTetherMainButtonClick);

  const runSpeedTestBtn = byId("runSpeedTestBtn");
  if (runSpeedTestBtn) runSpeedTestBtn.addEventListener("click", runTetherSpeedTest);

  const optimizeNetworkBtn = byId("optimizeNetworkBtn");
  if (optimizeNetworkBtn) optimizeNetworkBtn.addEventListener("click", optimizeNetworkSpeed);

  const refreshTetherBtn = byId("refreshTetherBtn");
  if (refreshTetherBtn) refreshTetherBtn.addEventListener("click", () => refreshTetheringAndDevices(true));

  const tetherTabAndroid = byId("tetherTabAndroid");
  if (tetherTabAndroid) tetherTabAndroid.addEventListener("click", () => {
    state.userSelectedPlatform = "android";
    switchTetherPlatform("android");
  });

  const tetherTabIos = byId("tetherTabIos");
  if (tetherTabIos) tetherTabIos.addEventListener("click", () => {
    state.userSelectedPlatform = "ios";
    switchTetherPlatform("ios");
  });

  const openTetherSettingsDirectBtn = byId("openTetherSettingsDirectBtn");
  if (openTetherSettingsDirectBtn) {
    openTetherSettingsDirectBtn.addEventListener("click", openPhoneSettings);
  }

  const launchTetherkitBtn = byId("launchTetherkitBtn");
  if (launchTetherkitBtn) {
    launchTetherkitBtn.addEventListener("click", async () => {
      try {
        const res = await fetchJSON("/api/usb/tether/tetherkit/launch", { method: "POST" });
        if (res && res.ok) {
          Toast.info("🔌 TetherKit app opened on Mac.");
        } else {
          Toast.error(res?.error || "Could not launch TetherKit.");
        }
      } catch (e) {
        Toast.error("Failed to launch TetherKit.");
      }
    });
  }

  // Master USB Ethernet Feature Enable/Disable Toggle
  const tetherFeatureMasterToggle = byId("tetherFeatureMasterToggle");
  if (tetherFeatureMasterToggle) {
    tetherFeatureMasterToggle.addEventListener("change", () => {
      setTetherFeatureEnabled(tetherFeatureMasterToggle.checked);
    });
  }

  const enableTetherFeatureBtn = byId("enableTetherFeatureBtn");
  if (enableTetherFeatureBtn) {
    enableTetherFeatureBtn.addEventListener("click", () => {
      setTetherFeatureEnabled(true);
    });
  }

  // Tether Guide Accordion Toggle & Copy Command
  const tetherGuideToggle = byId("tetherGuideToggle");
  const tetherGuideBody = byId("tetherGuideBody");
  const tetherGuideToggleArrow = byId("tetherGuideToggleArrow");
  if (tetherGuideToggle && tetherGuideBody) {
    tetherGuideToggle.addEventListener("click", () => {
      const isHidden = tetherGuideBody.classList.toggle("hidden");
      if (tetherGuideToggleArrow) {
        tetherGuideToggleArrow.textContent = isHidden ? "▼ Show Details" : "▲ Hide Details";
      }
    });
  }

  const copyTetherkitCmdBtn = byId("copyTetherkitCmdBtn");
  if (copyTetherkitCmdBtn) {
    copyTetherkitCmdBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      window.copyToClipboard("brew install XiaoMiku01/tap/tetherkit", "📋 Copied: brew install XiaoMiku01/tap/tetherkit");
    });
  }

  // Initial check of tethering status and periodic status check (fast 3s polling for immediate plug & play response)
  refreshTetheringAndDevices();
  setInterval(() => {
    refreshTetheringAndDevices();
  }, 3000);

  // Background USB Device Scanner every 6 seconds if in USB mode
  setInterval(() => {
    if (state.connectionMode === "usb") {
      scanUsbDevices(false);
    }
  }, 6000);

  // =========================================================================
  // Android Screen Mirroring Controls (with Master ON/OFF Switch)
  // =========================================================================
  const mirrorMasterToggle = byId("mirrorMasterToggle");
  const mirrorMasterStateBadge = byId("mirrorMasterStateBadge");
  const mirrorDisabledBox = byId("mirrorDisabledBox");
  const mirrorActiveBody = byId("mirrorActiveBody");
  const enableMirrorBtn = byId("enableMirrorBtn");

  function setMirrorMasterState(enabled) {
    if (mirrorMasterToggle) mirrorMasterToggle.checked = enabled;
    if (mirrorMasterStateBadge) {
      mirrorMasterStateBadge.textContent = enabled ? "Enabled" : "Disabled";
      mirrorMasterStateBadge.className = enabled
        ? "status-badge status-connected"
        : "status-badge status-disconnected";
    }
    if (enabled) {
      mirrorDisabledBox?.classList.add("hidden");
      mirrorActiveBody?.classList.remove("hidden");
    } else {
      stopWebMirror();
      mirrorDisabledBox?.classList.remove("hidden");
      mirrorActiveBody?.classList.add("hidden");
    }
  }

  if (mirrorMasterToggle) {
    mirrorMasterToggle.addEventListener("change", () => {
      setMirrorMasterState(mirrorMasterToggle.checked);
      if (mirrorMasterToggle.checked) {
        Toast.success("Android Screen Mirroring turned ON");
      } else {
        Toast.info("Android Screen Mirroring turned OFF");
      }
    });
  }

  if (enableMirrorBtn) {
    enableMirrorBtn.addEventListener("click", () => {
      setMirrorMasterState(true);
      Toast.success("Android Screen Mirroring turned ON");
    });
  }

  // --- Android Wired Screen Mirroring ---
  const mirrorAndroidWiredPanel = byId("mirrorAndroidWiredPanel");
  const launchAndroidScrcpyBtn = byId("launchAndroidScrcpyBtn");
  const toggleAndroidWebMirrorBtn = byId("toggleAndroidWebMirrorBtn");
  const closeAndroidWebMirrorBtn = byId("closeAndroidWebMirrorBtn");
  const androidWebMirrorBox = byId("androidWebMirrorBox");
  const androidWebMirrorImg = byId("androidWebMirrorImg");
  const androidWiredStatusMsg = byId("androidWiredStatusMsg");

  // General Screen Mirror Launch helper
  async function launchScreenMirror(params, btnElement, statusElement) {
    if (btnElement) setButtonLoading(btnElement, true);
    if (statusElement) {
      statusElement.classList.add("hidden");
      statusElement.classList.remove("error");
    }

    try {
      const res = await fetch("/api/screen-mirror/launch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(typeof params === "string" ? { method: params } : params),
      });
      const data = await res.json();
      if (res.ok && data.ok) {
        Toast.success(data.message || "Launched successfully!");
        if (statusElement) {
          statusElement.textContent = `✅ ${data.message}`;
          statusElement.classList.remove("hidden");
        }
        return data;
      } else {
        const errMsg = data.error || "Failed to launch screen mirroring.";
        Toast.error(errMsg);
        if (statusElement) {
          statusElement.textContent = `⚠️ ${errMsg}`;
          statusElement.classList.remove("hidden");
          statusElement.classList.add("error");
        }
      }
    } catch (err) {
      Toast.error(`Connection error: ${err.message}`);
      if (statusElement) {
        statusElement.textContent = `❌ ${err.message}`;
        statusElement.classList.remove("hidden");
        statusElement.classList.add("error");
      }
    } finally {
      if (btnElement) setButtonLoading(btnElement, false);
    }
  }

  // Mirror Configuration & Performance Helper
  function getMirrorOptions() {
    const fullDuplex = document.getElementById("mirrorFullDuplex")?.checked ?? true;
    const powerOffOnClose = document.getElementById("mirrorPowerOffOnClose")?.checked ?? true;
    const lagFree = document.getElementById("mirrorLagFree")?.checked ?? true;
    const audioForward = document.getElementById("mirrorAudioForward")?.checked ?? false;

    // In Full Duplex mode, phone screen stays ON (turn_screen_off = false).
    // If Full Duplex is unchecked, Stealth Mode is used (turn_screen_off = true).
    const turnScreenOff = !fullDuplex;

    // Save preferences
    try {
      localStorage.setItem("mirror_full_duplex", fullDuplex ? "1" : "0");
      localStorage.setItem("mirror_power_off_on_close", powerOffOnClose ? "1" : "0");
      localStorage.setItem("mirror_lag_free", lagFree ? "1" : "0");
      localStorage.setItem("mirror_audio_forward", audioForward ? "1" : "0");
    } catch (_) {}

    return {
      turn_screen_off: turnScreenOff,
      power_off_on_close: powerOffOnClose,
      stay_awake: true,
      wake_device: true,
      no_audio: !audioForward,
      max_fps: lagFree ? 60 : 0,
      max_size: lagFree ? 1024 : 0, // 1024 for lightning-fast, zero-delay free movement without encoder bottleneck
      bit_rate: lagFree ? "4M" : "10M",
      video_buffer: 0,
    };
  }

  // Restore mirror preferences from localStorage
  try {
    const sFullDuplex = localStorage.getItem("mirror_full_duplex");
    if (sFullDuplex !== null && document.getElementById("mirrorFullDuplex")) {
      document.getElementById("mirrorFullDuplex").checked = sFullDuplex === "1";
    }
    const sPowerOff = localStorage.getItem("mirror_power_off_on_close");
    if (sPowerOff !== null && document.getElementById("mirrorPowerOffOnClose")) {
      document.getElementById("mirrorPowerOffOnClose").checked = sPowerOff === "1";
    }
    const sLagFree = localStorage.getItem("mirror_lag_free");
    if (sLagFree !== null && document.getElementById("mirrorLagFree")) {
      document.getElementById("mirrorLagFree").checked = sLagFree === "1";
    }
    const sAudio = localStorage.getItem("mirror_audio_forward");
    if (sAudio !== null && document.getElementById("mirrorAudioForward")) {
      document.getElementById("mirrorAudioForward").checked = sAudio === "1";
    }
  } catch (_) {}

  // Add change listeners to update localStorage on toggle
  ["mirrorFullDuplex", "mirrorPowerOffOnClose", "mirrorLagFree", "mirrorAudioForward"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("change", () => {
        getMirrorOptions();
      });
    }
  });

  // Android: Wired USB Device Checklist
  const mirrorWiredDeviceChecklist = byId("mirrorWiredDeviceChecklist");
  const wiredDeviceBadge = byId("wiredDeviceBadge");
  const noWiredDeviceWarning = byId("noWiredDeviceWarning");
  const refreshWiredDevicesBtn = byId("refreshWiredDevicesBtn");

  function getSelectedWiredSerial() {
    const checked = document.querySelector('input[name="wiredDeviceItem"]:checked');
    if (checked && checked.value) return checked.value.trim();
    const first = document.querySelector('input[name="wiredDeviceItem"]');
    return first ? first.value.trim() : "";
  }

  async function fetchWiredDevices() {
    if (!mirrorWiredDeviceChecklist) return;
    try {
      const res = await fetch("/api/screen-mirror/status");
      const data = await res.json();
      if (!data.ok) return;

      const allAndroid = data.android_devices || [];
      const usbDevices = allAndroid.filter((d) => d.connection_type === "usb");

      const currentSelection = getSelectedWiredSerial();
      mirrorWiredDeviceChecklist.innerHTML = "";

      if (usbDevices.length === 0) {
        if (wiredDeviceBadge) {
          wiredDeviceBadge.textContent = "No USB Phone";
          wiredDeviceBadge.className = "device-status-badge badge-disconnected";
        }
        noWiredDeviceWarning?.classList.remove("hidden");
      } else {
        noWiredDeviceWarning?.classList.add("hidden");

        usbDevices.forEach((dev, idx) => {
          const isSelected = currentSelection ? currentSelection === dev.serial : idx === 0;
          const card = document.createElement("div");
          card.className = `device-checkbox-item ${isSelected ? "selected" : ""}`;

          const inputId = `wiredDev_${dev.serial.replace(/[^a-zA-Z0-9]/g, "_")}`;
          const modelName = dev.model || dev.name || "Android Phone";

          card.innerHTML = `
            <input type="checkbox" id="${inputId}" name="wiredDeviceItem" value="${dev.serial}" ${isSelected ? "checked" : ""} />
            <label for="${inputId}" class="device-checkbox-label" style="cursor: pointer; width: 100%;">
              <strong>📱 ${modelName} (${dev.serial})</strong>
              <small>Direct USB Cable • Zero-Lag Ready</small>
            </label>
          `;

          // Radio-like behavior for device checkboxes
          const input = card.querySelector("input");
          input.addEventListener("change", (e) => {
            if (e.target.checked) {
              document.querySelectorAll('input[name="wiredDeviceItem"]').forEach((other) => {
                if (other !== e.target) {
                  other.checked = false;
                  other.closest(".device-checkbox-item")?.classList.remove("selected");
                }
              });
              card.classList.add("selected");
            } else {
              e.target.checked = true;
              card.classList.add("selected");
            }
          });

          card.addEventListener("click", (e) => {
            if (e.target.tagName !== "INPUT" && e.target.tagName !== "LABEL") {
              input.checked = true;
              input.dispatchEvent(new Event("change"));
            }
          });

          mirrorWiredDeviceChecklist.appendChild(card);
        });

        if (wiredDeviceBadge) {
          wiredDeviceBadge.textContent = `🟢 Connected (${usbDevices.length})`;
          wiredDeviceBadge.className = "device-status-badge badge-connected";
        }
      }
    } catch (err) {
      console.debug("Failed fetching wired mirror devices:", err);
    }
  }

  if (refreshWiredDevicesBtn) {
    refreshWiredDevicesBtn.addEventListener("click", () => {
      fetchWiredDevices();
      Toast.info("Rescanning connected USB devices...");
    });
  }

  // Initial fetch on script load & polling
  fetchWiredDevices();
  setInterval(() => {
    if (document.visibilityState === "visible") {
      fetchWiredDevices();
    }
  }, 4000);

  // Android: Remote Phone Controls (Wake & Stealth PIN Unlock)
  const wakeAndroidPhoneBtn = byId("wakeAndroidPhoneBtn");
  if (wakeAndroidPhoneBtn) {
    wakeAndroidPhoneBtn.addEventListener("click", async () => {
      setButtonLoading(wakeAndroidPhoneBtn, true);
      const serial = getSelectedWiredSerial() || undefined;
      try {
        const res = await fetch("/api/screen-mirror/android/wake", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ serial }),
        });
        const data = await res.json();
        if (data.ok) {
          Toast.success("Phone display woken up!");
        } else {
          Toast.error(data.error || "Failed to wake phone.");
        }
      } catch (err) {
        Toast.error(`Wake error: ${err.message}`);
      } finally {
        setButtonLoading(wakeAndroidPhoneBtn, false);
      }
    });
  }

  // Physical Screen Off / On Toggle (Keep scrcpy active on Mac)
  const phoneScreenOffBtn = byId("phoneScreenOffBtn");
  const phoneScreenOnBtn = byId("phoneScreenOnBtn");

  async function setScreenPower(mode, btnElement) {
    if (btnElement) setButtonLoading(btnElement, true);
    try {
      const res = await fetch("/api/screen-mirror/android/screen-power", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ power_mode: mode }),
      });
      const data = await res.json();
      if (data.ok) {
        if (mode === "off") {
          phoneScreenOffBtn?.classList.add("active");
          phoneScreenOnBtn?.classList.remove("active");
          Toast.success("🕶️ Phone screen turned OFF. Full access continues through your Mac!");
        } else {
          phoneScreenOnBtn?.classList.add("active");
          phoneScreenOffBtn?.classList.remove("active");
          Toast.success("💡 Phone screen turned ON. Both devices can move simultaneously!");
        }
      } else {
        Toast.error(data.error || "Failed to toggle screen power.");
      }
    } catch (err) {
      Toast.error(`Screen power error: ${err.message}`);
    } finally {
      if (btnElement) setButtonLoading(btnElement, false);
    }
  }

  if (phoneScreenOffBtn) {
    phoneScreenOffBtn.addEventListener("click", () => setScreenPower("off", phoneScreenOffBtn));
  }
  if (phoneScreenOnBtn) {
    phoneScreenOnBtn.addEventListener("click", () => setScreenPower("on", phoneScreenOnBtn));
  }

  // ==========================================
  // Android Pattern & PIN Unlock Modal Logic
  // ==========================================
  const openPatternUnlockModalBtn = byId("openPatternUnlockModalBtn");
  const patternUnlockModal = byId("patternUnlockModal");
  const closePatternUnlockModal = byId("closePatternUnlockModal");
  const patternModeTabBtn = byId("patternModeTabBtn");
  const pinModeTabBtn = byId("pinModeTabBtn");
  const patternPadView = byId("patternPadView");
  const pinPadView = byId("pinPadView");
  const patternCanvas = byId("patternCanvas");
  const patternFeedback = byId("patternFeedback");
  const devicePinInput = byId("devicePinInput");
  const rememberPatternCheck = byId("rememberPatternCheck");
  const clearPatternBtn = byId("clearPatternBtn");
  const submitPatternUnlockBtn = byId("submitPatternUnlockBtn");

  let unlockMode = "pattern"; // 'pattern' or 'pin'
  let selectedDots = []; // Array of dot indices 1..9
  let isDraggingPattern = false;
  let currentPointerPos = null;

  // Grid setup for 240x240 canvas: 3 rows, 3 cols
  const dotCoords = {
    1: { x: 40, y: 40 },
    2: { x: 120, y: 40 },
    3: { x: 200, y: 40 },
    4: { x: 40, y: 120 },
    5: { x: 120, y: 120 },
    6: { x: 200, y: 120 },
    7: { x: 40, y: 200 },
    8: { x: 120, y: 200 },
    9: { x: 200, y: 200 },
  };

  function drawPatternPad() {
    if (!patternCanvas) return;
    const ctx = patternCanvas.getContext("2d");
    ctx.clearRect(0, 0, 240, 240);

    // Draw lines between selected dots
    if (selectedDots.length > 0) {
      ctx.beginPath();
      ctx.strokeStyle = "#10b981";
      ctx.lineWidth = 5;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      const startPt = dotCoords[selectedDots[0]];
      ctx.moveTo(startPt.x, startPt.y);
      for (let i = 1; i < selectedDots.length; i++) {
        const pt = dotCoords[selectedDots[i]];
        ctx.lineTo(pt.x, pt.y);
      }
      if (isDraggingPattern && currentPointerPos) {
        ctx.lineTo(currentPointerPos.x, currentPointerPos.y);
      }
      ctx.stroke();
    }

    // Draw all 9 dots
    for (let i = 1; i <= 9; i++) {
      const pt = dotCoords[i];
      const isSelected = selectedDots.includes(i);

      // Outer glow / circle
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, isSelected ? 22 : 16, 0, Math.PI * 2);
      ctx.fillStyle = isSelected ? "rgba(16, 185, 129, 0.2)" : "rgba(255, 255, 255, 0.05)";
      ctx.fill();
      ctx.strokeStyle = isSelected ? "#10b981" : "rgba(255, 255, 255, 0.2)";
      ctx.lineWidth = isSelected ? 2.5 : 1.5;
      ctx.stroke();

      // Inner dot
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, isSelected ? 8 : 5, 0, Math.PI * 2);
      ctx.fillStyle = isSelected ? "#34d399" : "rgba(255, 255, 255, 0.6)";
      ctx.fill();

      // Dot number label
      ctx.font = "10px sans-serif";
      ctx.fillStyle = isSelected ? "#a7f3d0" : "rgba(255, 255, 255, 0.3)";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(i, pt.x, pt.y);
    }
  }

  function getDotAtPos(x, y) {
    const threshold = 30;
    for (let i = 1; i <= 9; i++) {
      const pt = dotCoords[i];
      const dist = Math.hypot(x - pt.x, y - pt.y);
      if (dist <= threshold) return i;
    }
    return null;
  }

  function getCanvasPos(evt) {
    const rect = patternCanvas.getBoundingClientRect();
    const clientX = evt.touches ? evt.touches[0].clientX : evt.clientX;
    const clientY = evt.touches ? evt.touches[0].clientY : evt.clientY;
    return {
      x: (clientX - rect.left) * (patternCanvas.width / rect.width),
      y: (clientY - rect.top) * (patternCanvas.height / rect.height),
    };
  }

  if (patternCanvas) {
    const handleStart = (e) => {
      e.preventDefault();
      const pos = getCanvasPos(e);
      const dot = getDotAtPos(pos.x, pos.y);
      if (dot) {
        isDraggingPattern = true;
        selectedDots = [dot];
        currentPointerPos = pos;
        drawPatternPad();
        if (patternFeedback) {
          patternFeedback.textContent = `Pattern: Dot ${dot}`;
          patternFeedback.style.color = "var(--text-muted)";
        }
      }
    };

    const handleMove = (e) => {
      if (!isDraggingPattern) return;
      e.preventDefault();
      const pos = getCanvasPos(e);
      currentPointerPos = pos;
      const dot = getDotAtPos(pos.x, pos.y);
      if (dot && !selectedDots.includes(dot)) {
        selectedDots.push(dot);
        if (patternFeedback) patternFeedback.textContent = `Pattern: ${selectedDots.join(" ➔ ")}`;
      }
      drawPatternPad();
    };

    const handleEnd = (e) => {
      if (!isDraggingPattern) return;
      isDraggingPattern = false;
      currentPointerPos = null;
      drawPatternPad();
      if (patternFeedback) {
        if (selectedDots.length < 4) {
          patternFeedback.textContent = `⚠️ Android requires at least 4 dots (selected ${selectedDots.length})`;
          patternFeedback.style.color = "#f87171";
        } else {
          patternFeedback.textContent = `✅ Pattern ready (${selectedDots.length} dots: ${selectedDots.join(" ➔ ")})`;
          patternFeedback.style.color = "#34d399";
        }
      }
    };

    patternCanvas.addEventListener("mousedown", handleStart);
    window.addEventListener("mousemove", handleMove);
    window.addEventListener("mouseup", handleEnd);

    patternCanvas.addEventListener("touchstart", handleStart, { passive: false });
    window.addEventListener("touchmove", handleMove, { passive: false });
    window.addEventListener("touchend", handleEnd);
  }

  if (clearPatternBtn) {
    clearPatternBtn.addEventListener("click", () => {
      selectedDots = [];
      isDraggingPattern = false;
      currentPointerPos = null;
      drawPatternPad();
      if (devicePinInput) devicePinInput.value = "";
      if (patternFeedback) {
        patternFeedback.textContent = "Connect at least 4 dots to unlock";
        patternFeedback.style.color = "var(--text-muted)";
      }
    });
  }

  // Toggle Pattern vs PIN tab
  if (patternModeTabBtn && pinModeTabBtn) {
    patternModeTabBtn.addEventListener("click", () => {
      unlockMode = "pattern";
      patternModeTabBtn.classList.add("active", "btn-primary");
      patternModeTabBtn.classList.remove("btn-secondary");
      pinModeTabBtn.classList.remove("active", "btn-primary");
      pinModeTabBtn.classList.add("btn-secondary");
      patternPadView?.classList.remove("hidden");
      pinPadView?.classList.add("hidden");
      drawPatternPad();
    });

    pinModeTabBtn.addEventListener("click", () => {
      unlockMode = "pin";
      pinModeTabBtn.classList.add("active", "btn-primary");
      pinModeTabBtn.classList.remove("btn-secondary");
      patternModeTabBtn.classList.remove("active", "btn-primary");
      patternModeTabBtn.classList.add("btn-secondary");
      patternPadView?.classList.add("hidden");
      pinPadView?.classList.remove("hidden");
      devicePinInput?.focus();
    });
  }

  // Open modal
  if (openPatternUnlockModalBtn) {
    openPatternUnlockModalBtn.addEventListener("click", () => {
      patternUnlockModal?.classList.remove("hidden");
      const savedPattern = localStorage.getItem("flashdrop_saved_pattern");
      if (savedPattern) {
        try {
          const parsed = JSON.parse(savedPattern);
          if (Array.isArray(parsed) && parsed.length >= 4) {
            selectedDots = parsed;
            if (rememberPatternCheck) rememberPatternCheck.checked = true;
            if (patternFeedback) {
              patternFeedback.textContent = `⚡ Loaded saved pattern (${selectedDots.join(" ➔ ")})`;
              patternFeedback.style.color = "#60a5fa";
            }
          }
        } catch (_) {}
      }
      setTimeout(drawPatternPad, 50);
    });
  }

  // Close modal
  if (closePatternUnlockModal) {
    closePatternUnlockModal.addEventListener("click", () => {
      patternUnlockModal?.classList.add("hidden");
    });
  }

  // Submit Unlock
  if (submitPatternUnlockBtn) {
    submitPatternUnlockBtn.addEventListener("click", async () => {
      const serial = getSelectedWiredSerial() || undefined;

      let payload = { serial };
      if (unlockMode === "pattern") {
        if (selectedDots.length < 4) {
          Toast.error("Please connect at least 4 dots for an Android pattern.");
          return;
        }
        payload.pattern = selectedDots;
        if (rememberPatternCheck?.checked) {
          localStorage.setItem("flashdrop_saved_pattern", JSON.stringify(selectedDots));
        } else {
          localStorage.removeItem("flashdrop_saved_pattern");
        }
      } else {
        const pin = devicePinInput?.value?.trim();
        if (!pin) {
          Toast.error("Please enter your PIN or passcode.");
          return;
        }
        payload.pin = pin;
      }

      setButtonLoading(submitPatternUnlockBtn, true);
      try {
        const res = await fetch("/api/screen-mirror/android/unlock", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (data.ok) {
          Toast.success("🔓 " + (data.message || "Phone unlocked successfully! Black screen removed."));
          patternUnlockModal?.classList.add("hidden");
        } else {
          Toast.error(data.error || "Failed to unlock device.");
        }
      } catch (err) {
        Toast.error(`Unlock request failed: ${err.message}`);
      } finally {
        setButtonLoading(submitPatternUnlockBtn, false);
      }
    });
  }

  if (devicePinInput) {
    devicePinInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") submitPatternUnlockBtn?.click();
    });
  }

  // Android: Launch scrcpy (Wired)
  if (launchAndroidScrcpyBtn) {
    launchAndroidScrcpyBtn.addEventListener("click", () => {
      const selectedSerial = getSelectedWiredSerial();
      if (!selectedSerial) {
        Toast.error("No USB device selected. Please connect your phone with a USB cable.");
        noWiredDeviceWarning?.classList.remove("hidden");
        if (androidWiredStatusMsg) {
          androidWiredStatusMsg.textContent = "⚠️ No USB device detected. Please connect your phone with a USB cable and ensure USB Debugging is ON.";
          androidWiredStatusMsg.classList.remove("hidden");
          androidWiredStatusMsg.classList.add("error");
        }
        return;
      }
      const opts = getMirrorOptions();
      launchScreenMirror({
        method: "android_scrcpy",
        connection_type: "usb",
        serial: selectedSerial,
        ...opts,
      }, launchAndroidScrcpyBtn, androidWiredStatusMsg);
    });
  }

  // Android: Live Web Mirror In-Browser stream
  let _webMirrorRunning = false;
  function startWebMirror() {
    if (!androidWebMirrorBox || !androidWebMirrorImg) return;
    androidWebMirrorBox.classList.remove("hidden");
    _webMirrorRunning = true;

    function fetchNextFrame() {
      if (!_webMirrorRunning || androidWebMirrorBox.classList.contains("hidden")) return;
      const img = new Image();
      const timestamp = Date.now();
      img.onload = () => {
        if (_webMirrorRunning) {
          androidWebMirrorImg.src = img.src;
          setTimeout(fetchNextFrame, 180);
        }
      };
      img.onerror = () => {
        if (_webMirrorRunning) {
          setTimeout(fetchNextFrame, 750);
        }
      };
      img.src = `/api/screen-mirror/android/frame?_t=${timestamp}`;
    }

    fetchNextFrame();
  }

  function stopWebMirror() {
    _webMirrorRunning = false;
    if (androidWebMirrorBox) androidWebMirrorBox.classList.add("hidden");
  }

  if (toggleAndroidWebMirrorBtn) {
    toggleAndroidWebMirrorBtn.addEventListener("click", () => {
      if (androidWebMirrorBox?.classList.contains("hidden")) {
        startWebMirror();
      } else {
        stopWebMirror();
      }
    });
  }

  if (closeAndroidWebMirrorBtn) {
    closeAndroidWebMirrorBtn.addEventListener("click", stopWebMirror);
  }

  // Click on Web Mirror sends touch tap to phone
  if (androidWebMirrorImg) {
    androidWebMirrorImg.addEventListener("click", async (e) => {
      const rect = androidWebMirrorImg.getBoundingClientRect();
      const clickX = e.clientX - rect.left;
      const clickY = e.clientY - rect.top;
      const naturalW = androidWebMirrorImg.naturalWidth || rect.width;
      const naturalH = androidWebMirrorImg.naturalHeight || rect.height;

      const phoneX = Math.round((clickX / rect.width) * naturalW);
      const phoneY = Math.round((clickY / rect.height) * naturalH);

      try {
        await fetch("/api/screen-mirror/android/tap", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ x: phoneX, y: phoneY }),
        });
      } catch (tapErr) {
        // silent tap failure
      }
    });
  }

  // Periodic check for detected mobile/browser clients & live incoming deliveries
  setInterval(() => {
    if (state.connectionMode === "wifi") {
      checkDetectedClients(false);
    }
  }, 4000);

  setInterval(() => {
    sendWebPeerHeartbeat();
  }, 2500);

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

