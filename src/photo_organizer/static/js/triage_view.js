/** Keyboard-driven fast triage modal for _Revision_Manual items. */

import * as api from "./api.js";
import { el, escapeHtml, pushActivity, showToast, state } from "./state.js";

let triageItems = [];
let triageIndex = 0;
let lastYearMonth = `${new Date().getFullYear()}-${String(new Date().getMonth() + 1).padStart(2, "0")}`;
let onTriageMutated = async () => {};

function renderTriageItem() {
  const modal = el("triage-modal");
  const img = el("triage-img");
  const meta = el("triage-meta");
  const counter = el("triage-counter");
  const ymInput = el("triage-year-month");
  if (!modal || !triageItems.length) return;
  if (triageIndex >= triageItems.length) triageIndex = triageItems.length - 1;
  if (triageIndex < 0) triageIndex = 0;
  const item = triageItems[triageIndex];
  if (item.captured_at && String(item.captured_at).length >= 7) {
    lastYearMonth = String(item.captured_at).slice(0, 7);
  }
  if (ymInput && !ymInput.value) ymInput.value = lastYearMonth;
  if (img) {
    img.src = `/api/thumbnails/${encodeURIComponent(item.id)}`;
    img.alt = item.target_filename || item.id;
  }
  if (counter) counter.textContent = `${triageIndex + 1} / ${triageItems.length}`;
  if (meta) {
    meta.textContent = `${item.target_filename || item.id} · ${item.target_folder || "_Revision_Manual"}`;
  }
}

async function applyTriageAction(action) {
  if (!state.jobId || !triageItems.length) return;
  const item = triageItems[triageIndex];
  const ym = el("triage-year-month")?.value.trim() || lastYearMonth;
  if (ym.length >= 7) lastYearMonth = ym.slice(0, 7);
  try {
    await api.batchClassifyMedia(state.jobId, [{ item_id: item.id, action, year_month: lastYearMonth }]);
    pushActivity(`Triage (${action}): ${item.target_filename || item.id}`);
    triageItems.splice(triageIndex, 1);
    if (!triageItems.length) {
      el("triage-modal")?.close();
      showToast("Triage completado.", "ok");
      await onTriageMutated();
      return;
    }
    renderTriageItem();
    await onTriageMutated();
  } catch (err) {
    showToast(err.message, "error");
  }
}

export function openTriageModal(items, startItemId = null) {
  triageItems = Array.isArray(items) ? [...items] : [];
  if (!triageItems.length) {
    showToast("No hay elementos para revisar en esta vista.", "info");
    return;
  }
  const foundIdx = startItemId ? triageItems.findIndex((it) => it.id === startItemId) : 0;
  triageIndex = foundIdx >= 0 ? foundIdx : 0;
  renderTriageItem();
  el("triage-modal")?.showModal();
}

export function bindTriageEvents(onMutated) {
  onTriageMutated = onMutated;
  el("btn-open-triage")?.addEventListener("click", () => openTriageModal(state.lastItems || []));
  el("btn-triage-close")?.addEventListener("click", () => el("triage-modal")?.close());
  el("btn-triage-prev")?.addEventListener("click", () => {
    if (triageIndex > 0) {
      triageIndex -= 1;
      renderTriageItem();
    }
  });
  el("btn-triage-next")?.addEventListener("click", () => {
    if (triageIndex < triageItems.length - 1) {
      triageIndex += 1;
      renderTriageItem();
    }
  });
  document.querySelectorAll("button[data-triage-action]").forEach((btn) => {
    btn.addEventListener("click", () => applyTriageAction(btn.dataset.triageAction));
  });

  el("triage-modal")?.addEventListener("keydown", (ev) => {
    if (ev.target && ["INPUT", "SELECT", "TEXTAREA"].includes(ev.target.tagName)) return;
    if (ev.key === "ArrowLeft") {
      ev.preventDefault();
      if (triageIndex > 0) {
        triageIndex -= 1;
        renderTriageItem();
      }
    } else if (ev.key === "ArrowRight") {
      ev.preventDefault();
      if (triageIndex < triageItems.length - 1) {
        triageIndex += 1;
        renderTriageItem();
      }
    } else if (ev.key === "1") {
      ev.preventDefault();
      applyTriageAction("memories");
    } else if (ev.key === "2") {
      ev.preventDefault();
      applyTriageAction("captures");
    } else if (ev.key === "3") {
      ev.preventDefault();
      applyTriageAction("social");
    } else if (ev.key === "Delete" || ev.key === "Backspace") {
      ev.preventDefault();
      applyTriageAction("exclude");
    }
  });
}

export function bindExportSummaryEvents() {
  el("btn-export")?.addEventListener("click", async () => {
    if (!state.jobId) return;
    try {
      const s = await api.fetchExportSummary(state.jobId);
      const body = el("export-summary-body");
      if (body) {
        const sizeTxt = s.total_gb >= 1 ? `${s.total_gb} GB` : `${s.total_mb} MB`;
        body.innerHTML = `
          <div><strong>Listos para exportar:</strong> ${s.ready_count}</div>
          <div><strong>Duplicados omitidos:</strong> ${s.duplicates_count}</div>
          <div><strong>Pendientes en _Revision_Manual:</strong> ${s.manual_review_count}</div>
          <div><strong>Carpeta destino:</strong> <span class="mono-wrap">${escapeHtml(s.dest_dir)}</span></div>
          <div><strong>Espacio requerido:</strong> ${sizeTxt}</div>
          <div class="muted">Modo delta activo: solo se copiarán archivos pendientes (only_pending).</div>`;
      }
      el("export-summary-modal")?.showModal();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-export-cancel")?.addEventListener("click", () => el("export-summary-modal")?.close());
  el("btn-export-confirm")?.addEventListener("click", async () => {
    el("export-summary-modal")?.close();
    if (!state.jobId) return;
    showToast("Exportando archivos...", "info");
    try {
      const res = await api.exportTree({
        job_id: state.jobId,
        batch_size: Number(el("batch-size")?.value || 100),
        solo_primer_lote: Boolean(el("solo-primer-lote")?.checked),
        incremental_mode: true,
        only_pending: true,
        master_index_path: el("master-index-path")?.value.trim() || null,
      });
      el("btn-open-dest")?.classList.remove("hidden");
      showToast(`Exportación lista: ${res.exported || 0} archivos.`, "ok");
      pushActivity(`Exportados ${res.exported || 0} archivos`);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}
