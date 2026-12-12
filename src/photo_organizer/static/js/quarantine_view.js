/** Quarantine modal controller: list, restore, and permanently empty quarantined items. */

import * as api from "./api.js";
import { el, escapeHtml, showToast, state } from "./state.js";

export async function refreshQuarantineModal(onMutated) {
  const list = el("quarantine-list");
  const countEl = el("quarantine-count");
  if (!list) return;
  try {
    const data = await api.fetchQuarantine(state.jobId);
    const items = data.items || [];
    if (countEl) countEl.textContent = String(items.length);
    list.innerHTML = items.length
      ? items
          .map(
            (it) =>
              `<div class="quarantine-row"><span>${escapeHtml(it.target_filename || it.id)} · ` +
              `<span class="muted">${escapeHtml(it.target_folder || "")}</span></span>` +
              `<button type="button" class="btn secondary small" data-q-restore="${escapeHtml(it.id)}">` +
              `Restaurar</button></div>`
          )
          .join("")
      : '<p class="muted">No hay archivos en cuarentena.</p>';
    list.querySelectorAll("[data-q-restore]").forEach((btn) =>
      btn.addEventListener("click", async () => {
        await api.restoreQuarantine({ item_ids: [btn.dataset.qRestore], job_id: state.jobId });
        showToast("Elemento restaurado.", "ok");
        await refreshQuarantineModal(onMutated);
        await onMutated();
      })
    );
  } catch (err) {
    showToast(err.message, "error");
  }
}

export function bindQuarantineModal(onMutated) {
  const qModal = el("quarantine-modal");
  const openQuarantine = async () => {
    qModal?.showModal();
    await refreshQuarantineModal(onMutated);
  };
  el("btn-open-quarantine")?.addEventListener("click", openQuarantine);
  el("btn-open-quarantine-top")?.addEventListener("click", openQuarantine);
  el("btn-quarantine-close")?.addEventListener("click", () => qModal?.close());
  el("btn-quarantine-restore-all")?.addEventListener("click", async () => {
    const data = await api.fetchQuarantine(state.jobId);
    const ids = (data.items || []).map((i) => i.id);
    if (!ids.length) return;
    await api.restoreQuarantine({ item_ids: ids, job_id: state.jobId });
    showToast(`${ids.length} elementos restaurados.`, "ok");
    await refreshQuarantineModal(onMutated);
    await onMutated();
  });
  el("btn-quarantine-empty")?.addEventListener("click", async () => {
    const res = await api.emptyQuarantine(state.jobId);
    showToast(`Cuarentena vaciada (${res.deleted_files} archivos borrados).`, "ok");
    await refreshQuarantineModal(onMutated);
    await onMutated();
  });
}
