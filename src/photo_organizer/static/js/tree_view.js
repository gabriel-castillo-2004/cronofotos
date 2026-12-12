/** Folder tree rendering, collapsible root sections, inline actions, and resizer. */

import * as api from "./api.js";
import { el, escapeHtml, pushActivity, showToast, state } from "./state.js";

const GROUP_LABELS = {
  "01_Recuerdos": "01 · Recuerdos",
  "02_Capturas_y_Documentos": "02 · Capturas y Documentos",
  "03_Redes_y_Descargas": "03 · Redes y Descargas",
  _Revision_Manual: "_Revisión Manual",
  _Omitidos_Ya_En_Biblioteca: "_Omitidos (Ya en Biblioteca)",
};

function getGroupKey(folder) {
  const parts = String(folder || "").split("/");
  return parts[0] || "Otros";
}

function getShortLabel(folder) {
  const parts = String(folder || "").split("/");
  if (parts.length >= 3 && parts[0] === "01_Recuerdos") return parts.slice(2).join("/");
  if (parts.length >= 2) return parts.slice(1).join("/");
  return folder;
}

export async function loadTree(onSelectFolder, onTreeMutated) {
  return renderFolderTree(onSelectFolder, onTreeMutated);
}

export function renderFolderTree(onSelectFolder, onTreeMutated) {
  const ul = el("folder-list");
  if (!ul) return;
  const query = (el("folder-filter-input")?.value || "").trim().toLowerCase();
  const visible = state.folders.filter((f) => !query || f.folder.toLowerCase().includes(query));

  if (!visible.length) {
    ul.innerHTML = `<li class="muted" style="padding:0.75rem 0.5rem;">${
      state.folders.length ? "Sin coincidencias para el filtro." : "Sin carpetas aún."
    }</li>`;
    return;
  }

  const groups = new Map();
  for (const f of visible) {
    const g = getGroupKey(f.folder);
    if (!groups.has(g)) groups.set(g, { items: [], total: 0 });
    const entry = groups.get(g);
    entry.items.push(f);
    entry.total += Number(f.count || 0);
  }

  ul.innerHTML = "";
  for (const [gKey, gData] of groups.entries()) {
    const isCollapsed = state.collapsedGroups.has(gKey) && !query;
    const header = document.createElement("li");
    header.className = `tree-group-header${isCollapsed ? " collapsed" : ""}`;
    header.setAttribute("aria-expanded", String(!isCollapsed));
    header.innerHTML = `<span class="tree-group-toggle">${isCollapsed ? "▸" : "▾"}</span>
      <span class="tree-group-title">${escapeHtml(GROUP_LABELS[gKey] || gKey)}</span>
      <span class="tree-group-meta">· ${gData.total}</span>`;
    header.addEventListener("click", () => {
      if (state.collapsedGroups.has(gKey)) state.collapsedGroups.delete(gKey);
      else state.collapsedGroups.add(gKey);
      renderFolderTree(onSelectFolder, onTreeMutated);
    });
    ul.appendChild(header);

    if (isCollapsed) continue;
    for (const f of gData.items) {
      const li = document.createElement("li");
      const active = state.selectedFolder === f.folder;
      li.className = `folder-row${active ? " active" : ""}`;
      li.setAttribute("role", "treeitem");
      li.title = f.folder;
      li.innerHTML = `
        <span class="folder-label" title="${escapeHtml(f.folder)}">${escapeHtml(getShortLabel(f.folder))}</span>
        <span class="folder-inline-actions">
          <button type="button" class="icon-btn btn-inline-rename" data-act="rename" title="Renombrar carpeta" aria-label="Renombrar">✏️</button>
          <button type="button" class="icon-btn" data-act="merge" title="Fusionar con otra carpeta" aria-label="Fusionar">🔗</button>
          <button type="button" class="icon-btn" data-act="split" title="Dividir carpeta" aria-label="Dividir">✂️</button>
        </span>
        <span class="folder-count">${f.count}</span>`;
      li.addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-act]");
        if (btn) {
          ev.stopPropagation();
          handleInlineFolderAction(btn.dataset.act, f.folder, onTreeMutated);
          return;
        }
        state.selectedFolder = state.selectedFolder === f.folder ? null : f.folder;
        state.page = 1;
        onSelectFolder();
      });
      ul.appendChild(li);
    }
  }
}

async function handleInlineFolderAction(action, folder, onTreeMutated) {
  if (!state.jobId) return;
  try {
    if (action === "rename") {
      const next = window.prompt("Nuevo nombre o ruta para la carpeta:", folder);
      if (!next || next.trim() === folder) return;
      await api.renameFolder(state.jobId, folder, next.trim());
      if (state.selectedFolder === folder) state.selectedFolder = next.trim();
      showToast(`Carpeta renombrada a ${next.trim()}`, "ok");
      pushActivity(`Renombrada: ${folder} → ${next.trim()}`);
    } else if (action === "merge") {
      const target = window.prompt(`Fusionar "${folder}" dentro de qué carpeta destino:`, folder);
      if (!target || target.trim() === folder) return;
      await api.mergeFolders(state.jobId, folder, target.trim());
      if (state.selectedFolder === folder) state.selectedFolder = target.trim();
      showToast(`Carpeta fusionada en ${target.trim()}`, "ok");
      pushActivity(`Fusionada: ${folder} → ${target.trim()}`);
    } else if (action === "split") {
      const mode = window.confirm("¿Dividir por salto GPS? (Cancelar = dividir por día)") ? "gps" : "day";
      const res = await api.splitFolder(state.jobId, folder, mode);
      showToast(`Carpeta dividida (${res.groups || 1} subcarpetas)`, "ok");
      pushActivity(`Dividida (${mode}): ${folder}`);
    }
    await onTreeMutated();
  } catch (err) {
    showToast(err.message, "error");
  }
}

export function initWorkspaceResizer() {
  const resizer = el("workspace-resizer");
  const workspace = document.querySelector(".workspace");
  if (!resizer || !workspace) return;
  let dragging = false;

  resizer.addEventListener("mousedown", (ev) => {
    ev.preventDefault();
    dragging = true;
    document.body.style.cursor = "col-resize";
  });
  window.addEventListener("mousemove", (ev) => {
    if (!dragging) return;
    const rect = workspace.getBoundingClientRect();
    const width = Math.min(540, Math.max(240, ev.clientX - rect.left));
    workspace.style.setProperty("--tree-width", `${Math.round(width)}px`);
  });
  window.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    document.body.style.cursor = "";
  });
}

export async function refreshSnapshotsSelect() {
  const sel = el("snapshot-select");
  if (!sel || !state.jobId) return;
  try {
    const res = await api.fetchTreeSnapshots(state.jobId);
    const list = res.snapshots || [];
    sel.innerHTML =
      '<option value="">Versiones del árbol...</option>' +
      list.map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)}</option>`).join("");
  } catch {
    // ignore
  }
}

export function bindTreeEvents(onSelectFolder, onTreeMutated) {
  el("folder-filter-input")?.addEventListener("input", () => renderFolderTree(onSelectFolder, onTreeMutated));
  el("btn-clean-generic-names")?.addEventListener("click", async () => {
    if (!state.jobId) return showToast("Primero organiza o selecciona un trabajo.", "error");
    try {
      const res = await api.cleanGenericNames(state.jobId);
      showToast(`Limpieza lista (${res.updated || 0} elementos actualizados).`, "ok");
      pushActivity(`Nombres Takeout limpiados (${res.folders_cleaned || 0} carpetas)`);
      const pop = el("recluster-popover");
      if (pop) pop.open = false;
      await onTreeMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-save-snapshot")?.addEventListener("click", async () => {
    if (!state.jobId) return showToast("Primero organiza una carpeta.", "error");
    const name = window.prompt("Nombre de la versión del árbol (ej. Base 24h):");
    if (!name || !name.trim()) return;
    try {
      await api.createTreeSnapshot(state.jobId, name.trim());
      await refreshSnapshotsSelect();
      showToast(`Versión "${name.trim()}" guardada.`, "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-restore-snapshot")?.addEventListener("click", async () => {
    const sid = el("snapshot-select")?.value;
    if (!sid) return showToast("Selecciona una versión para restaurar.", "error");
    try {
      const res = await api.restoreTreeSnapshot(sid);
      showToast(`Versión "${res.name}" restaurada.`, "ok");
      await onTreeMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  el("btn-recluster-tree")?.addEventListener("click", async () => {
    if (!state.jobId) return showToast("Primero organiza o selecciona un trabajo.", "error");
    try {
      const hours = Number(el("recluster-hours")?.value || 24);
      const separate = Boolean(el("recluster-separate")?.checked ?? true);
      const preserve = Boolean(el("recluster-preserve")?.checked ?? true);
      const res = await api.reclusterTree({
        job_id: state.jobId,
        time_gap_hours: hours,
        separate_captures: separate,
        preserve_manual: preserve,
      });
      showToast(`Árbol regenerado (${res.updated || 0} elementos actualizados).`, "ok");
      pushActivity(`Árbol regenerado (ventana ${hours}h)`);
      const pop = el("recluster-popover");
      if (pop) pop.open = false;
      await onTreeMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  el("btn-rename-folder")?.addEventListener("click", () => {
    if (!state.selectedFolder) return showToast("Selecciona una carpeta primero.", "error");
    handleInlineFolderAction("rename", state.selectedFolder, onTreeMutated);
  });
  el("btn-merge-folder")?.addEventListener("click", () => {
    if (!state.selectedFolder) return showToast("Selecciona una carpeta primero.", "error");
    handleInlineFolderAction("merge", state.selectedFolder, onTreeMutated);
  });
  el("btn-split-folder")?.addEventListener("click", () => {
    if (!state.selectedFolder) return showToast("Selecciona una carpeta primero.", "error");
    handleInlineFolderAction("split", state.selectedFolder, onTreeMutated);
  });
  el("btn-create-folder")?.addEventListener("click", async () => {
    if (!state.jobId) return showToast("Primero organiza una carpeta.", "error");
    const name = window.prompt("Ruta de la nueva carpeta (ej. 01_Recuerdos/2025/Viaje):");
    if (!name || !name.trim()) return;
    try {
      await api.createFolder(state.jobId, name.trim());
      showToast(`Carpeta creada: ${name.trim()}`, "ok");
      await onTreeMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}
