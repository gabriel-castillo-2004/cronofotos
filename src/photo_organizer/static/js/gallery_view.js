/** Gallery grid, unified search + filter popover, smart albums, and preview pane. */

import * as api from "./api.js";
import { el, escapeHtml, showToast, state } from "./state.js";
import { openTriageModal } from "./triage_view.js";

export function showPreview(item) {
  const pane = el("preview-pane");
  const box = el("preview-box");
  if (!pane || !box) return;
  pane.classList.remove("hidden");
  const tags = Array.isArray(item.tags) && item.tags.length ? item.tags.join(", ") : "—";
  box.innerHTML = `
    <img class="preview-img" src="/api/thumbnails/${encodeURIComponent(item.id)}" alt="${escapeHtml(item.target_filename || item.id)}" />
    <div style="margin-bottom:0.65rem;">
      <button type="button" id="btn-preview-triage" class="btn secondary small">Modo Triage rápido (teclado)</button>
    </div>
    <dl class="preview-meta">
      <dt>Archivo destino</dt><dd>${escapeHtml(item.target_filename || "—")}</dd>
      <dt>Carpeta</dt><dd>${escapeHtml(item.target_folder || "—")}</dd>
      <dt>Fecha</dt><dd>${escapeHtml(item.captured_at || "Sin fecha")}</dd>
      <dt>Ubicación</dt><dd>${escapeHtml(item.location_label || "—")}</dd>
      <dt>Etiquetas</dt><dd>${escapeHtml(tags)}</dd>
      <dt>Origen</dt><dd class="mono-wrap">${escapeHtml(item.source_path || "—")}</dd>
    </dl>`;
  el("btn-preview-triage")?.addEventListener("click", () => openTriageModal(state.lastItems || [item], item.id));
}

export function hidePreview() {
  el("preview-pane")?.classList.add("hidden");
}

export function renderItemsGrid(items) {
  state.lastItems = items || [];
  const grid = el("items-grid");
  if (!grid) return;
  if (!items || !items.length) {
    grid.innerHTML = `
      <div class="empty-state">
        <h3>${state.folders.length ? "Sin elementos en esta vista" : "Aún no hay elementos escaneados"}</h3>
        <p class="empty-state-note muted">${
          state.folders.length
            ? "Prueba limpiar los filtros o seleccionar otra carpeta del árbol."
            : "Tus archivos originales nunca se modifican ni se eliminan."
        }</p>
      </div>`;
    return;
  }
  grid.innerHTML = "";
  for (const item of items) {
    const card = document.createElement("article");
    card.className = "item-card";
    card.setAttribute("role", "listitem");
    card.tabIndex = 0;
    const fname = item.target_filename || item.source_path?.split(/[\\/]/).pop() || item.id;
    const dateShort = item.captured_at ? String(item.captured_at).slice(0, 10) : "Sin fecha";
    const loc = item.location_label ? ` · ${item.location_label}` : "";
    card.innerHTML = `
      <div class="item-thumb-wrap">
        <img loading="lazy" src="/api/thumbnails/${encodeURIComponent(item.id)}" alt="${escapeHtml(fname)}" />
      </div>
      <div class="item-info">
        <div class="item-name" title="${escapeHtml(fname)}">${escapeHtml(fname)}</div>
        <div class="item-meta">${escapeHtml(dateShort + loc)}</div>
      </div>`;
    card.addEventListener("click", () => showPreview(item));
    card.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        showPreview(item);
      }
    });
    grid.appendChild(card);
  }
}

export function renderSmartAlbumsList(albums, onQueryChanged) {
  const ul = el("smart-albums-list");
  if (!ul) return;
  state.smartAlbums = albums || [];
  if (!state.smartAlbums.length) {
    ul.innerHTML = '<li class="muted" style="font-size:0.82rem;padding:0.2rem 0.25rem;">Sin álbumes guardados.</li>';
    return;
  }
  ul.innerHTML = "";
  for (const alb of state.smartAlbums) {
    const li = document.createElement("li");
    const active = state.activeSmartAlbumId === alb.id;
    li.className = `smart-album-row${active ? " active" : ""}`;
    li.innerHTML = `
      <button type="button" class="smart-album-btn">
        <span>${escapeHtml(alb.icon || "📁")} ${escapeHtml(alb.name)}</span>
        <span class="folder-count">${alb.count ?? 0}</span>
      </button>
      <button type="button" class="icon-btn smart-album-del" title="Eliminar álbum" aria-label="Eliminar álbum">×</button>`;
    li.querySelector(".smart-album-btn").addEventListener("click", () => {
      if (state.activeSmartAlbumId === alb.id) {
        clearAllFilters();
      } else {
        state.activeSmartAlbumId = alb.id;
        const f = alb.filters || {};
        state.searchQuery = f.q || "";
        state.tagsQuery = f.tags || "";
        state.dateFrom = f.date_from || "";
        state.dateTo = f.date_to || "";
        state.orientationFilter = f.orientation || "";
        syncFilterInputs();
      }
      state.page = 1;
      onQueryChanged();
    });
    li.querySelector(".smart-album-del").addEventListener("click", async (ev) => {
      ev.stopPropagation();
      try {
        await api.deleteSmartAlbum(alb.id);
        if (state.activeSmartAlbumId === alb.id) state.activeSmartAlbumId = null;
        onQueryChanged();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    ul.appendChild(li);
  }
}

export function syncFilterInputs() {
  if (el("filter-search")) el("filter-search").value = state.searchQuery;
  if (el("filter-tags")) el("filter-tags").value = state.tagsQuery;
  if (el("filter-date-from")) el("filter-date-from").value = state.dateFrom;
  if (el("filter-date-to")) el("filter-date-to").value = state.dateTo;
  document.querySelectorAll(".chip[data-filter-orientation]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.filterOrientation === state.orientationFilter);
  });
  updateClearFiltersUi();
}

export function clearAllFilters() {
  state.searchQuery = "";
  state.tagsQuery = "";
  state.dateFrom = "";
  state.dateTo = "";
  state.orientationFilter = "";
  state.activeSmartAlbumId = null;
  syncFilterInputs();
}

export function updateClearFiltersUi() {
  const hasFilter = Boolean(
    state.searchQuery || state.tagsQuery || state.dateFrom || state.dateTo || state.orientationFilter || state.activeSmartAlbumId
  );
  el("btn-clear-filters")?.classList.toggle("hidden", !hasFilter);
  el("btn-clear-folder-filter")?.classList.toggle("hidden", !state.selectedFolder);
}

export function bindGalleryEvents(onQueryChanged) {
  let searchTimer = null;
  const triggerDebounced = () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.page = 1;
      state.activeSmartAlbumId = null;
      updateClearFiltersUi();
      onQueryChanged();
    }, 180);
  };

  el("filter-search")?.addEventListener("input", (ev) => {
    state.searchQuery = ev.target.value.trim();
    triggerDebounced();
  });
  el("filter-tags")?.addEventListener("input", (ev) => {
    state.tagsQuery = ev.target.value.trim();
    triggerDebounced();
  });
  el("filter-date-from")?.addEventListener("change", (ev) => {
    state.dateFrom = ev.target.value;
    state.page = 1;
    updateClearFiltersUi();
    onQueryChanged();
  });
  el("filter-date-to")?.addEventListener("change", (ev) => {
    state.dateTo = ev.target.value;
    state.page = 1;
    updateClearFiltersUi();
    onQueryChanged();
  });

  document.querySelectorAll(".chip[data-filter-orientation]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ori = btn.dataset.filterOrientation || "";
      state.orientationFilter = state.orientationFilter === ori ? "" : ori;
      state.page = 1;
      syncFilterInputs();
      onQueryChanged();
    });
  });
  document.querySelectorAll(".chip[data-filter-tag]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tag = btn.dataset.filterTag || "";
      state.tagsQuery = state.tagsQuery === tag ? "" : tag;
      state.page = 1;
      syncFilterInputs();
      onQueryChanged();
    });
  });
  document.querySelectorAll(".chip[data-filter-date-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const yr = new Date().getFullYear();
      state.dateFrom = state.dateFrom === `${yr}-01-01` ? "" : `${yr}-01-01`;
      state.dateTo = state.dateFrom ? `${yr}-12-31` : "";
      state.page = 1;
      syncFilterInputs();
      onQueryChanged();
    });
  });

  el("btn-clear-filters")?.addEventListener("click", () => {
    clearAllFilters();
    state.page = 1;
    onQueryChanged();
  });
  el("btn-clear-folder-filter")?.addEventListener("click", () => {
    state.selectedFolder = null;
    state.page = 1;
    updateClearFiltersUi();
    onQueryChanged();
  });
  el("btn-save-smart-album")?.addEventListener("click", async () => {
    const name = window.prompt("Nombre del álbum inteligente:");
    if (!name || !name.trim()) return;
    try {
      await api.createSmartAlbum({
        job_id: state.jobId,
        name: name.trim(),
        q: state.searchQuery || null,
        tags: state.tagsQuery || null,
        date_from: state.dateFrom || null,
        date_to: state.dateTo || null,
        orientation: state.orientationFilter || null,
      });
      showToast(`Álbum "${name.trim()}" guardado.`, "ok");
      onQueryChanged();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-prev-page")?.addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      onQueryChanged();
    }
  });
  el("btn-next-page")?.addEventListener("click", () => {
    if (state.page * state.pageSize < state.total) {
      state.page += 1;
      onQueryChanged();
    }
  });
  el("btn-close-preview")?.addEventListener("click", hidePreview);
}
