/** Main entry point: progressive-disclosure stage controller, SSE, and event wiring. */

import * as api from "./api.js";
import {
  bindGalleryEvents,
  renderItemsGrid,
  renderSmartAlbumsList,
  updateClearFiltersUi,
} from "./gallery_view.js";
import { applyTheme, bindSettingsAndAiEvents, renderHealthSummary } from "./settings_ai.js";
import { el, escapeHtml, pushActivity, showToast, state } from "./state.js";
import { bindTreeEvents, initWorkspaceResizer, renderFolderTree } from "./tree_view.js";

const STATUS_LABELS = {
  "idle": "En espera",
  "scanning": "Escaneando",
  "paused": "Pausado",
  "completed": "Completado",
  "partial": "Parcial",
  "failed": "Error",
};

const BATCH_STATUS_LABELS = {
  pendiente: "Pendiente",
  en_proceso: "En proceso",
  completado: "Completado",
  error: "Error",
};

const PHASE_LABELS = {
  1: "1/4 Depurando duplicados",
  2: "2/4 Clasificando fotos y capturas",
  3: "3/4 Nombrando carpetas con IA",
  4: "4/4 Listo",
};

export function setUiStage(nextStage) {
  state.stage = nextStage;
  document.body.dataset.stage = nextStage;
  el("setup-card")?.classList.toggle("is-compact-strip", nextStage === "curate");
  el("setup-card")?.classList.toggle("is-hidden", nextStage === "scanning");
  el("progress-panel")?.classList.toggle("is-hidden", nextStage === "setup");
  el("workspace-main")?.classList.toggle("is-hidden", nextStage !== "curate");
  el("filter-bar")?.classList.toggle("is-hidden", nextStage !== "curate");
  el("btn-change-folders")?.classList.toggle("hidden", nextStage !== "curate");
}

function updatePhaseStepper(phaseLabel) {
  const match = String(phaseLabel || "").match(/^(\d)\//);
  const num = match ? Number(match[1]) : 1;
  document.querySelectorAll(".phase-step").forEach((node) => {
    const p = Number(node.dataset.phase || 0);
    node.classList.toggle("active", p === num);
    node.classList.toggle("done", p < num);
  });
}

function updateBatchList(batches) {
  const list = el("batch-list");
  const countEl = el("batch-summary-count");
  if (countEl) countEl.textContent = `${batches.length} lotes`;
  if (!list) return;
  list.innerHTML = batches
    .map(
      (b, idx) => `<div class="batch-row">
        <span>${escapeHtml(b.label || `Lote ${b.batch_index || idx + 1} de ${batches.length}`)}</span>
        <span class="badge">${escapeHtml(BATCH_STATUS_LABELS[b.status] || b.status)}</span>
        <span>${b.processed_items}/${b.total_items}</span>
      </div>`
    )
    .join("");
}

export function applyProgressSnapshot(snap) {
  if (!snap || !snap.job_id) return;
  state.lastSnap = snap;
  state.jobId = snap.job_id;
  const total = Number(snap.total_files || 0);
  const done = Number(snap.processed_files || 0);
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;

  if (el("progress-bar")) el("progress-bar").value = pct;
  if (el("progress-phase")) el("progress-phase").textContent = snap.phase_label || PHASE_LABELS[1];
  const statusText = STATUS_LABELS[snap.status] || snap.status || "En espera";
  if (el("progress-stage")) el("progress-stage").textContent = `Estado: ${statusText}`;
  if (el("progress-stats")) {
    el("progress-stats").textContent = `${done} / ${total} archivos · ${snap.items_per_sec || 0} archivos/s`;
  }
  if (el("cnt-new")) el("cnt-new").textContent = String(snap.new_count || 0);
  if (el("cnt-dups")) el("cnt-dups").textContent = String(snap.duplicates_count || 0);
  if (el("cnt-screenshots")) el("cnt-screenshots").textContent = String(snap.screenshots_count || 0);
  if (el("cnt-placeholders")) el("cnt-placeholders").textContent = String(snap.placeholders_count || 0);
  el("cnt-placeholders-chip")?.classList.toggle("hidden", !(snap.placeholders_count > 0));

  updatePhaseStepper(snap.phase_label);
  updateBatchList(snap.batches || []);
  if (snap.phase_label && snap.phase_label !== state.lastPhase) {
    state.lastPhase = snap.phase_label;
    pushActivity(snap.phase_label);
  }

  const running = snap.status === "scanning" || snap.status === "paused";
  if (el("btn-pause")) el("btn-pause").disabled = snap.status !== "scanning";
  if (el("btn-resume")) el("btn-resume").disabled = snap.status !== "paused";
  const exportBtn = el("btn-export");
  if (exportBtn) {
    const ready = !running && (snap.status === "completed" || snap.status === "partial" || state.folders.length > 0);
    exportBtn.disabled = !ready;
    exportBtn.classList.toggle("ready-export", ready);
    exportBtn.classList.toggle("primary", ready);
  }

  if (running) {
    setUiStage("scanning");
  } else if (snap.status === "completed" || snap.status === "partial") {
    refreshTree();
  }
}

export async function refreshTree() {
  try {
    const data = await api.fetchTree({
      job_id: state.jobId,
      folder: state.selectedFolder,
      page: state.page,
      page_size: state.pageSize,
      q: state.searchQuery,
      tags: state.tagsQuery,
      date_from: state.dateFrom,
      date_to: state.dateTo,
      orientation: state.orientationFilter,
    });
    if (data.job_id) state.jobId = data.job_id;
    state.folders = data.folders || [];
    state.total = Number(data.total || 0);
    const hasData = state.total > 0 || state.folders.length > 0;
    const isRunning = state.lastSnap && ["scanning", "paused"].includes(state.lastSnap.status);
    if (!isRunning) setUiStage(hasData ? "curate" : "setup");

    renderFolderTree(refreshTree, refreshTree);
    renderItemsGrid(data.items || []);
    if (el("current-folder-title")) {
      el("current-folder-title").textContent = state.selectedFolder || "Elementos";
    }
    const maxPage = Math.max(1, Math.ceil(state.total / state.pageSize));
    if (el("page-info")) el("page-info").textContent = `Página ${state.page} de ${maxPage} (${state.total})`;
    if (el("btn-prev-page")) el("btn-prev-page").disabled = state.page <= 1;
    if (el("btn-next-page")) el("btn-next-page").disabled = state.page >= maxPage;
    updateClearFiltersUi();

    const exportBtn = el("btn-export");
    if (exportBtn && hasData && !isRunning) {
      exportBtn.disabled = false;
      exportBtn.classList.add("ready-export", "primary");
    }

    const albumsRes = await api.fetchSmartAlbums(state.jobId);
    renderSmartAlbumsList(albumsRes.albums || [], refreshTree);
  } catch (err) {
    showToast(err.message, "error");
  }
}

function bindScanAndExportEvents() {
  el("btn-browse-source")?.addEventListener("click", async () => {
    const res = await api.browseFolder(el("source-dir")?.value || null);
    if (res.path && el("source-dir")) el("source-dir").value = res.path;
  });
  el("btn-browse-dest")?.addEventListener("click", async () => {
    const res = await api.browseFolder(el("dest-dir")?.value || null);
    if (res.path && el("dest-dir")) el("dest-dir").value = res.path;
  });
  el("btn-change-folders")?.addEventListener("click", () => setUiStage("setup"));

  el("btn-start")?.addEventListener("click", async () => {
    const source_dir = el("source-dir")?.value.trim() || "";
    const dest_dir = el("dest-dir")?.value.trim() || "";
    if (!source_dir || !dest_dir) return showToast("Indica Carpeta Origen y Carpeta Destino.", "error");
    try {
      setUiStage("scanning");
      const snap = await api.startScan({
        source_dir,
        dest_dir,
        batch_size: Number(el("batch-size")?.value || 100),
        solo_primer_lote: Boolean(el("solo-primer-lote")?.checked),
        time_gap_hours: Number(el("time-gap-hours")?.value || 4),
        gps_distance_km: Number(el("gps-distance-km")?.value || 25),
        incremental_mode: Boolean(el("incremental-mode")?.checked),
        master_index_path: el("master-index-path")?.value.trim() || null,
      });
      applyProgressSnapshot(snap);
    } catch (err) {
      setUiStage(state.folders.length ? "curate" : "setup");
      showToast(err.message, "error");
    }
  });
  el("btn-pause")?.addEventListener("click", () => api.pauseScan().then(applyProgressSnapshot).catch(() => {}));
  el("btn-resume")?.addEventListener("click", () => api.resumeScan().then(applyProgressSnapshot).catch(() => {}));

  el("btn-export")?.addEventListener("click", async () => {
    if (!state.jobId) return;
    showToast("Exportando archivos...", "info");
    try {
      const res = await api.exportTree({
        job_id: state.jobId,
        batch_size: Number(el("batch-size")?.value || 100),
        solo_primer_lote: Boolean(el("solo-primer-lote")?.checked),
        incremental_mode: Boolean(el("incremental-mode")?.checked),
        master_index_path: el("master-index-path")?.value.trim() || null,
      });
      el("btn-open-dest")?.classList.remove("hidden");
      showToast(`Exportación lista: ${res.exported || 0} archivos.`, "ok");
      pushActivity(`Exportados ${res.exported || 0} archivos`);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-open-dest")?.addEventListener("click", () =>
    api.openDestFolder(state.jobId, el("dest-dir")?.value.trim() || null).catch((e) => showToast(e.message, "error"))
  );
  el("btn-export-plan")?.addEventListener("click", async () => {
    try {
      const res = await api.exportPlan(state.jobId);
      showToast(`Plan exportado en ${res.plan_path || "_cronofotos_plan.json"}`, "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-import-plan")?.addEventListener("click", () => el("import-plan-file")?.click());
  el("import-plan-file")?.addEventListener("change", async (ev) => {
    const file = ev.target.files?.[0];
    if (!file) return;
    try {
      const plan = JSON.parse(await file.text());
      await api.importPlan({ job_id: state.jobId, plan });
      showToast("Plan importado correctamente.", "ok");
      await refreshTree();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-refine-tree")?.addEventListener("click", async () => {
    try {
      const res = await api.refineTree({ job_id: state.jobId, dest_dir: el("dest-dir")?.value.trim() || null });
      showToast(`Árbol refinado (${res.moved || 0} archivos movidos).`, "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

async function init() {
  applyTheme(localStorage.getItem("cronofotos_theme") || "dark");
  initWorkspaceResizer();
  bindScanAndExportEvents();
  bindTreeEvents(refreshTree, refreshTree);
  bindGalleryEvents(refreshTree);
  bindSettingsAndAiEvents(refreshTree);

  try {
    renderHealthSummary(await api.fetchHealth());
  } catch {
    // ignore
  }
  await refreshTree();
  try {
    const es = new EventSource("/api/events");
    es.onmessage = (ev) => {
      try {
        applyProgressSnapshot(JSON.parse(ev.data));
      } catch {
        // ignore keep-alive
      }
    };
  } catch {
    // ignore
  }
}

document.addEventListener("DOMContentLoaded", init);
