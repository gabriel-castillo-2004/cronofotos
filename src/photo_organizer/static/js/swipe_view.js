/** Fullscreen Tinder-style Swipe curation mode with real-time SQLite persistence. */

import * as api from "./api.js";
import { bindQuarantineModal } from "./quarantine_view.js";
import { el, pushActivity, showToast, state } from "./state.js";

const VIDEO_EXTS = new Set([".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp", ".webm", ".mts", ".m2ts"]);

let swipeItems = [];
let swipeTotal = 0;
let swipePage = 1;
let swipeIndex = 0;
let keptCount = 0;
let pendingQuarantineCount = 0;
let loadingMore = false;
let onSwipeMutated = async () => {};

function isVideoItem(item) {
  return VIDEO_EXTS.has(String(item?.ext || "").toLowerCase());
}

function mediaFileUrl(item) {
  return item?.preview_url || `/api/media/${encodeURIComponent(item.id)}/file`;
}

function preloadNextImages() {
  for (let offset = 1; offset <= 3; offset += 1) {
    const next = swipeItems[swipeIndex + offset];
    if (next && !isVideoItem(next)) {
      const img = new Image();
      img.src = mediaFileUrl(next);
    }
  }
}

function updateSwipeCounter() {
  const counter = el("swipe-counter");
  const keptEl = el("swipe-kept-count");
  const discardEl = el("swipe-discard-count");
  const applyBtn = el("btn-swipe-apply");
  const cur = swipeItems.length ? Math.min(swipeIndex + 1, swipeItems.length) : 0;
  if (counter) counter.textContent = `${cur} / ${swipeTotal}`;
  if (keptEl) keptEl.textContent = String(keptCount);
  if (discardEl) discardEl.textContent = String(pendingQuarantineCount);
  if (applyBtn) {
    applyBtn.textContent = `Cuarentena (${pendingQuarantineCount})`;
    applyBtn.disabled = pendingQuarantineCount === 0;
    applyBtn.classList.toggle("has-pending", pendingQuarantineCount > 0);
  }
}

function resetCardTransform() {
  const card = el("swipe-card");
  if (card) {
    card.style.transform = "";
    card.classList.remove("is-dragging");
  }
  el("swipe-badge-keep")?.classList.remove("visible");
  el("swipe-badge-discard")?.classList.remove("visible");
}

function renderSwipeCard() {
  resetCardTransform();
  updateSwipeCounter();
  const img = el("swipe-img");
  const video = el("swipe-video");
  const audioBtn = el("btn-swipe-audio");
  const meta = el("swipe-meta");
  const empty = el("swipe-empty");

  if (!swipeItems.length || swipeIndex >= swipeItems.length) {
    if (img) img.classList.add("hidden");
    if (audioBtn) audioBtn.classList.add("hidden");
    if (video) {
      video.pause();
      video.removeAttribute("src");
      video.classList.add("hidden");
    }
    if (empty) empty.classList.remove("hidden");
    if (meta) meta.textContent = swipeItems.length ? "Fin del lote actual." : "Sin elementos pendientes en este alcance.";
    return;
  }
  if (empty) empty.classList.add("hidden");
  const item = swipeItems[swipeIndex];
  if (isVideoItem(item)) {
    if (img) img.classList.add("hidden");
    if (video) {
      video.src = mediaFileUrl(item);
      video.classList.remove("hidden");
      video.play().catch(() => {});
      if (audioBtn) {
        audioBtn.textContent = video.muted ? "🔇" : "🔊";
        audioBtn.classList.remove("hidden");
      }
    }
  } else {
    if (audioBtn) audioBtn.classList.add("hidden");
    if (video) {
      video.pause();
      video.removeAttribute("src");
      video.classList.add("hidden");
    }
    if (img) {
      img.src = mediaFileUrl(item);
      img.alt = item.target_filename || item.id;
      img.classList.remove("hidden");
    }
  }
  if (meta) {
    const dt = item.captured_at ? String(item.captured_at).slice(0, 10) : "Sin fecha";
    meta.textContent = `${item.target_filename || item.id} · ${item.target_folder || ""} · ${dt}`;
  }
  preloadNextImages();
  if (swipeIndex >= swipeItems.length - 10 && swipeItems.length < swipeTotal) {
    loadSwipePage(swipePage + 1, true, false);
  }
}

function populateScopeOptions(folders = state.folders) {
  const select = el("swipe-scope-select");
  if (!select) return;
  const current = select.value || state.selectedFolder || "__ALL__";
  const opts = ['<option value="__ALL__">Todas las carpetas</option>'];
  for (const f of folders || []) {
    const name = String(f.folder || "");
    if (!name || name === "_Duplicados" || name === "_Omitidos") continue;
    const esc = name.replace(/"/g, "&quot;");
    opts.push(`<option value="${esc}">${esc} (${f.count})</option>`);
  }
  select.innerHTML = opts.join("");
  if (current !== "__ALL__" && [...select.options].some((o) => o.value === current)) {
    select.value = current;
  }
}

async function loadSwipePage(page = 1, append = false, refreshScopes = false) {
  if (loadingMore) return;
  loadingMore = true;
  const scope = refreshScopes ? (el("swipe-scope-select")?.value || "__ALL__") : (el("swipe-scope-select")?.value || "__ALL__");
  const includeKept = Boolean(el("swipe-include-kept")?.checked);
  try {
    const data = await api.fetchCurateQueue({
      job_id: state.jobId,
      folder: scope === "__ALL__" ? undefined : scope,
      page,
      page_size: 200,
      include_kept: includeKept ? "true" : "false",
    });
    if (data.job_id && !state.jobId) state.jobId = data.job_id;
    if (refreshScopes && Array.isArray(data.folders)) {
      populateScopeOptions(data.folders);
    }
    const rows = data.items || [];
    swipeTotal = Number(data.total_items || rows.length);
    pendingQuarantineCount = Number(data.pending_quarantine_count || 0);
    keptCount = Number(data.kept_count || 0);
    swipePage = page;
    swipeItems = append ? [...swipeItems, ...rows] : rows;
    if (!append) swipeIndex = 0;
    renderSwipeCard();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    loadingMore = false;
  }
}

function decideSwipe(action) {
  if (swipeIndex >= swipeItems.length) return;
  const item = swipeItems[swipeIndex];
  const decision = action === "discard" ? "PENDING_QUARANTINE" : "KEEP";
  if (decision === "PENDING_QUARANTINE") {
    pendingQuarantineCount += 1;
  } else {
    keptCount += 1;
  }
  swipeIndex += 1;
  renderSwipeCard();
  api.recordCurateDecision({ item_id: item.id, decision }).catch((err) => showToast(err.message, "error"));
}

async function undoSwipe() {
  const scope = el("swipe-scope-select")?.value || "__ALL__";
  try {
    const res = await api.undoCurateDecision({
      folder: scope === "__ALL__" ? null : scope,
      job_id: state.jobId,
    });
    if (!res.restored || !res.item) {
      showToast("No hay decisiones previas para deshacer.", "info");
      return;
    }
    if (res.previous_status === "PENDING_QUARANTINE") {
      pendingQuarantineCount = Math.max(0, pendingQuarantineCount - 1);
    } else if (res.previous_status === "KEEP") {
      keptCount = Math.max(0, keptCount - 1);
    }
    swipeItems = swipeItems.filter((it) => it.id !== res.item.id);
    swipeItems.splice(swipeIndex, 0, res.item);
    swipeTotal += 1;
    renderSwipeCard();
    if (res.previous_status === "QUARANTINED") {
      await onSwipeMutated();
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

function bindTouchGestures() {
  const card = el("swipe-card");
  if (!card) return;
  let active = false;
  let startX = 0;
  let dx = 0;

  card.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0 && ev.pointerType === "mouse") return;
    active = true;
    startX = ev.clientX;
    dx = 0;
    card.classList.add("is-dragging");
    card.setPointerCapture?.(ev.pointerId);
  });
  card.addEventListener("pointermove", (ev) => {
    if (!active) return;
    dx = ev.clientX - startX;
    card.style.transform = `translateX(${dx}px) rotate(${dx * 0.04}deg)`;
    el("swipe-badge-keep")?.classList.toggle("visible", dx > 40);
    el("swipe-badge-discard")?.classList.toggle("visible", dx < -40);
  });
  const finishDrag = () => {
    if (!active) return;
    active = false;
    if (dx < -80) decideSwipe("discard");
    else if (dx > 80) decideSwipe("keep");
    else resetCardTransform();
  };
  card.addEventListener("pointerup", finishDrag);
  card.addEventListener("pointercancel", finishDrag);
}

export function bindSwipeEvents(refreshCallback) {
  onSwipeMutated = refreshCallback;
  const modal = el("swipe-modal");
  el("btn-open-swipe")?.addEventListener("click", async () => {
    modal?.showModal();
    await loadSwipePage(1, false, true);
  });
  el("btn-swipe-close")?.addEventListener("click", () => {
    el("swipe-video")?.pause();
    el("swipe-filters-popover")?.classList.add("hidden");
    modal?.close();
  });
  const filterBtn = el("btn-swipe-filters");
  const filterPop = el("swipe-filters-popover");
  filterBtn?.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const isHidden = filterPop?.classList.toggle("hidden");
    filterBtn.setAttribute("aria-expanded", String(!isHidden));
  });
  el("btn-swipe-audio")?.addEventListener("click", () => {
    const video = el("swipe-video");
    const audioBtn = el("btn-swipe-audio");
    if (!video || !audioBtn) return;
    video.muted = !video.muted;
    audioBtn.textContent = video.muted ? "🔇" : "🔊";
  });
  el("swipe-scope-select")?.addEventListener("change", () => {
    filterPop?.classList.add("hidden");
    loadSwipePage(1, false, false);
  });
  el("swipe-include-kept")?.addEventListener("change", () => loadSwipePage(1, false, true));
  el("btn-swipe-discard")?.addEventListener("click", () => decideSwipe("discard"));
  el("btn-swipe-keep")?.addEventListener("click", () => decideSwipe("keep"));
  el("btn-swipe-undo")?.addEventListener("click", undoSwipe);
  el("btn-swipe-apply")?.addEventListener("click", async () => {
    if (pendingQuarantineCount <= 0) return;
    try {
      const res = await api.applySwipeCuration({ quarantine_ids: [], job_id: state.jobId });
      pushActivity(`Cuarentena Swipe: ${res.quarantined_count} movidas, ${res.deleted_mirror_files} quitadas de Drive.`);
      showToast(`Movidas a cuarentena: ${res.quarantined_count} (${res.moved_files} archivos movidos).`, "ok");
      pendingQuarantineCount = 0;
      await onSwipeMutated();
      await loadSwipePage(1, false, true);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  bindQuarantineModal(refreshCallback);
  bindTouchGestures();
  document.addEventListener("keydown", (ev) => {
    if (!modal?.open) return;
    if (ev.key === "ArrowLeft" || ev.key === "a" || ev.key === "A") {
      ev.preventDefault();
      decideSwipe("discard");
    } else if (ev.key === "ArrowRight" || ev.key === "d" || ev.key === "D") {
      ev.preventDefault();
      decideSwipe("keep");
    } else if (ev.key === "z" || ev.key === "Z" || ev.key === "Backspace") {
      ev.preventDefault();
      undoSwipe();
    } else if (ev.key === " ") {
      const video = el("swipe-video");
      if (video && !video.classList.contains("hidden")) {
        ev.preventDefault();
        if (video.paused) video.play().catch(() => {});
        else video.pause();
      }
    } else if (ev.key === "Escape") {
      el("swipe-video")?.pause();
    }
  });
}
