const state = {
  jobId: null,
  selectedFolder: null,
  page: 1,
  pageSize: 40,
  totalItems: 0,
  treeItemCount: 0,
  folders: [],
  folderFilter: "",
  collapsedGroups: new Set(),
  items: [],
  sse: null,
  lastLoggedPlaceholders: 0,
  filters: {
    q: "",
    tags: "",
    date_from: "",
    date_to: "",
    orientation: "",
  },
  smartAlbums: [],
  activeSmartAlbumId: null,
  searchDebounceTimer: null,
};

const STATUS_LABELS = {
  "idle": "En espera",
};

function updateExportButtonState() {
  const exportBtn = $("btn-export");
  if (!exportBtn) return;
  const ready = Boolean(state.jobId) && state.treeItemCount > 0;
  exportBtn.disabled = !ready;
  exportBtn.classList.toggle("export-ready", ready);
}

const $ = (id) => document.getElementById(id);

const PHASE_MAP = {
  init: "1/4 Depurando duplicados",
  discovery: "1/4 Depurando duplicados",
  hashing: "1/4 Depurando duplicados",
  metadata: "2/4 Clasificando fotos y capturas",
  clustering: "3/4 Nombrando carpetas con IA",
  completed: "4/4 Listo",
  partial: "4/4 Listo",
};

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Error de servidor");
  }
  return res.json();
}

async function refreshHealth() {
  const health = await api("/api/health");
  const container = $("health-badges");
  container.innerHTML = "";
  const makeBadge = (label, ok) => {
    const span = document.createElement("span");
    span.className = `badge ${ok ? "ok" : "warn"}`;
    span.textContent = ok ? `${label}: OK` : `${label}: Fallback`;
    return span;
  };
  container.appendChild(makeBadge("ExifTool", health.exiftool_available));
  container.appendChild(makeBadge("FFmpeg", health.ffmpeg_available));

  const aiModel = health.ai_model || health.model || "gemini-4-hydrogen-medium";
  if (health.agy_ok) {
    const aiPill = document.createElement("span");
    aiPill.className = "badge ok";
    aiPill.textContent = `IA: agy OK · ${aiModel}`;
    container.appendChild(aiPill);
  } else {
    const aiBtn = document.createElement("button");
    aiBtn.type = "button";
    aiBtn.className = "badge warn badge-link";
    aiBtn.title = "Abrir Configuración para ajustar Antigravity CLI";
    aiBtn.textContent = "IA: Fallback local (agy no encontrado)";
    aiBtn.onclick = () => $("btn-settings")?.click();
    container.appendChild(aiBtn);
  }
}

function logActivity(message) {
  const list = $("activity-log");
  const latest = $("activity-latest");
  const now = new Date().toLocaleTimeString("es-MX", { hour12: false });
  const entryText = `[${now}] ${message}`;
  if (latest) {
    latest.textContent = entryText;
  }
  if (!list) return;
  const li = document.createElement("li");
  li.textContent = entryText;
  list.prepend(li);
  while (list.children.length > 60) {
    list.removeChild(list.lastChild);
  }
}

function showToast(message, variant = "ok") {
  const toast = $("result-toast");
  if (!toast) return;
  toast.textContent = message;
  toast.className = `toast-banner ${variant}`;
}

function setActionBusy(activeBtnId, busyText) {
  const actionIds = ["btn-start", "btn-ai-regenerate", "btn-ai-optimize", "btn-export"];
  const originals = {};
  for (const id of actionIds) {
    const el = $(id);
    if (!el) continue;
    originals[id] = el.textContent;
    el.disabled = true;
    if (id === activeBtnId && busyText) {
      el.innerHTML = `<span class="spinner" aria-hidden="true"></span> ${busyText}`;
    }
  }
  return () => {
    for (const id of actionIds) {
      const el = $(id);
      if (!el) continue;
      if (originals[id] !== undefined) {
        el.textContent = originals[id];
      }
      if (id === "btn-export") {
        updateExportButtonState();
      } else {
        el.disabled = false;
      }
    }
  };
}

function getBatchOptions() {
  const sizeEl = $("batch-size");
  const soloMain = $("solo-primer-lote");
  const soloAdv = $("chk-solo-lote-adv");
  const solo = Boolean((soloMain && soloMain.checked) || (soloAdv && soloAdv.checked));
  return {
    batch_size: sizeEl ? Number(sizeEl.value || 100) : 100,
    solo_primer_lote: solo,
  };
}

function renderBatches(batches) {
  const listEl = $("batch-list");
  const countEl = $("batch-summary-count");
  if (!listEl || !countEl) return;

  const items = Array.isArray(batches) ? batches : [];
  countEl.textContent = `${items.length} ${items.length === 1 ? "lote" : "lotes"}`;
  listEl.innerHTML = "";

  if (items.length === 0) {
    return;
  }

  const stateLabels = {
    pendiente: "pendiente",
    en_proceso: "en_proceso",
    completado: "completado",
    error: "error",
  };

  items.forEach((b, idx) => {
    const totalBatches = b.total_batches || items.length;
    const batchNum = b.batch_index || idx + 1;
    const status = stateLabels[b.status] || b.status || "pendiente";
    const total = Number(b.total_items || 0);
    const processed = Number(b.processed_items || 0);
    const dups = Number(b.duplicates_skipped || 0);
    const errors = Number(b.errors || 0);
    const elapsed = Number(b.elapsed_seconds || 0).toFixed(2);

    const card = document.createElement("div");
    card.className = `batch-card batch-status-${status}`;

    const header = document.createElement("div");
    header.className = "batch-card-header";

    const title = document.createElement("strong");
    title.textContent = `Lote ${batchNum} de ${totalBatches}`;

    const badge = document.createElement("span");
    badge.className = `badge batch-badge ${status}`;
    badge.textContent = status;

    header.appendChild(title);
    header.appendChild(badge);

    const prog = document.createElement("progress");
    prog.max = total > 0 ? total : 1;
    prog.value = processed;

    const meta = document.createElement("div");
    meta.className = "batch-card-meta";
    meta.textContent = `${processed} / ${total} elementos · ${dups} dup · ${elapsed}s${errors > 0 ? ` · ${errors} errores` : ""}`;

    card.appendChild(header);
    card.appendChild(prog);
    card.appendChild(meta);

    if (b.error_message) {
      const errEl = document.createElement("div");
      errEl.className = "batch-card-error";
      errEl.textContent = b.error_message;
      card.appendChild(errEl);
    }

    listEl.appendChild(card);
  });
}

function updateProgressUI(snap) {
  if (snap.job_id) state.jobId = snap.job_id;
  const phaseLabel = snap.phase_label || PHASE_MAP[snap.stage] || "1/4 Depurando duplicados";
  if ($("progress-phase")) $("progress-phase").textContent = phaseLabel;
  const statusText = STATUS_LABELS[snap.status] || snap.status || "En espera";
  $("progress-stage").textContent = `Estado: ${statusText}`;
  $("progress-stats").textContent =
    `${snap.processed_files} / ${snap.total_files} archivos · ${snap.items_per_sec} archivos/s`;

  const pct = snap.total_files > 0 ? Math.round((snap.processed_files / snap.total_files) * 100) : 0;
  $("progress-bar").value = snap.status === "completed" ? 100 : pct;

  const newCount = snap.new_count ?? Math.max(0, (snap.processed_files || 0) - (snap.duplicates_count || 0));
  if ($("cnt-new")) $("cnt-new").textContent = String(newCount);
  if ($("cnt-dups")) $("cnt-dups").textContent = String(snap.duplicates_count || 0);
  if ($("cnt-screenshots")) $("cnt-screenshots").textContent = String(snap.screenshots_count || 0);

  const placeholders = Number(snap.placeholders_count || 0);
  if ($("cnt-placeholders")) $("cnt-placeholders").textContent = String(placeholders);
  if ($("cnt-placeholders-chip")) {
    $("cnt-placeholders-chip").classList.toggle("hidden", placeholders <= 0);
  }
  if (placeholders > 0 && placeholders !== state.lastLoggedPlaceholders) {
    state.lastLoggedPlaceholders = placeholders;
    logActivity(`OneDrive: ${placeholders} archivo(s) solo-en-la-nube detectados y omitidos sin descargar.`);
  }

  const activePhaseNum = Number(phaseLabel[0]) || 1;
  document.querySelectorAll(".phase-step").forEach((el) => {
    const pNum = Number(el.getAttribute("data-phase") || 0);
    el.classList.toggle("active", pNum === activePhaseNum);
    el.classList.toggle("done", pNum < activePhaseNum || snap.status === "completed");
  });

  if ($("btn-pause")) $("btn-pause").disabled = snap.status !== "scanning";
  if ($("btn-resume")) $("btn-resume").disabled = snap.status !== "paused";

  if (Array.isArray(snap.batches) && snap.batches.length > 0) {
    renderBatches(snap.batches);
  }

  if (snap.status === "completed" || snap.status === "partial") {
    loadTree();
  }
}

function connectSSE() {
  if (state.sse) state.sse.close();
  const es = new EventSource("/api/events");
  es.onmessage = (evt) => {
    try {
      const snap = JSON.parse(evt.data);
      updateProgressUI(snap);
    } catch {
      // ignore malformed frames
    }
  };
  state.sse = es;
}

function parseFolderHierarchy(folderPath) {
  const parts = String(folderPath || "")
    .replace(/\\/g, "/")
    .split("/")
    .filter(Boolean);
  if (parts.length >= 3) {
    return {
      groupKey: `${parts[0]} · ${parts[1]}`,
      leafName: parts.slice(2).join(" / "),
    };
  }
  if (parts.length === 2) {
    if (/^\d{4}$/.test(parts[1])) {
      return {
        groupKey: `${parts[0]} · ${parts[1]}`,
        leafName: parts[1],
      };
    }
    return {
      groupKey: parts[0],
      leafName: parts[1],
    };
  }
  const single = parts[0] || String(folderPath || "General");
  return {
    groupKey: single,
    leafName: single,
  };
}

function hasActiveFilters() {
  const f = state.filters || {};
  return Boolean(
    (f.q && f.q.trim()) ||
      (f.tags && f.tags.trim()) ||
      (f.date_from && f.date_from.trim()) ||
      (f.date_to && f.date_to.trim()) ||
      (f.orientation && f.orientation.trim())
  );
}

function syncFilterUI() {
  const f = state.filters || {};
  if ($("filter-search")) $("filter-search").value = f.q || "";
  if ($("filter-tags")) $("filter-tags").value = f.tags || "";
  if ($("filter-date-from")) $("filter-date-from").value = f.date_from || "";
  if ($("filter-date-to")) $("filter-date-to").value = f.date_to || "";

  document.querySelectorAll(".chip[data-filter-orientation]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.filterOrientation === (f.orientation || ""));
  });

  const activeTags = new Set(
    String(f.tags || "")
      .split(",")
      .map((t) => t.trim().toLowerCase())
      .filter(Boolean)
  );
  document.querySelectorAll(".chip[data-filter-tag]").forEach((btn) => {
    const tag = String(btn.dataset.filterTag || "").toLowerCase();
    btn.classList.toggle("active", activeTags.has(tag));
  });

  const year = String(new Date().getFullYear());
  const isThisYear = f.date_from === `${year}-01-01` && f.date_to === `${year}-12-31`;
  document.querySelectorAll(".chip[data-filter-date-preset='this_year']").forEach((btn) => {
    btn.classList.toggle("active", isThisYear);
  });

  if ($("btn-clear-filters")) {
    $("btn-clear-filters").classList.toggle(
      "hidden",
      !hasActiveFilters() && !state.activeSmartAlbumId
    );
  }
}

async function loadSmartAlbums() {
  try {
    const params = new URLSearchParams();
    if (state.jobId) params.set("job_id", state.jobId);
    const qs = params.toString();
    const data = await api(`/api/smart-albums${qs ? `?${qs}` : ""}`);
    state.smartAlbums = data.albums || data.smart_albums || [];
    renderSmartAlbums();
  } catch (err) {
    // Non-fatal if server doesn't have albums yet
  }
}

function renderSmartAlbums() {
  const list = $("smart-albums-list");
  if (!list) return;
  list.innerHTML = "";
  const albums = state.smartAlbums || [];
  if (albums.length === 0) {
    const empty = document.createElement("li");
    empty.className = "smart-album-empty muted";
    empty.textContent = "Sin álbumes guardados";
    list.appendChild(empty);
    return;
  }

  for (const album of albums) {
    const li = document.createElement("li");
    li.className = "smart-album-item";
    if (state.activeSmartAlbumId === album.id) {
      li.classList.add("active");
    }
    li.dataset.albumId = album.id;

    const selectBtn = document.createElement("button");
    selectBtn.type = "button";
    selectBtn.className = "smart-album-btn";
    selectBtn.innerHTML = `<span class="smart-album-icon"></span><span class="smart-album-name"></span><span class="smart-album-count"></span>`;
    selectBtn.querySelector(".smart-album-icon").textContent = album.icon || "📁";
    selectBtn.querySelector(".smart-album-name").textContent = album.name;
    selectBtn.querySelector(".smart-album-count").textContent = String(album.count ?? 0);
    selectBtn.onclick = () => {
      const filters = album.filters || {};
      state.activeSmartAlbumId = album.id;
      state.selectedFolder = filters.folder || null;
      state.filters = {
        q: filters.q || "",
        tags: filters.tags || "",
        date_from: filters.date_from || "",
        date_to: filters.date_to || "",
        orientation: filters.orientation || "",
      };
      state.page = 1;
      syncFilterUI();
      renderSmartAlbums();
      loadTree();
    };

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "smart-album-delete";
    delBtn.title = "Eliminar álbum inteligente";
    delBtn.setAttribute("aria-label", `Eliminar ${album.name}`);
    delBtn.textContent = "×";
    delBtn.onclick = async (e) => {
      e.stopPropagation();
      try {
        await api(`/api/smart-albums/${encodeURIComponent(album.id)}`, "DELETE");
        if (state.activeSmartAlbumId === album.id) {
          state.activeSmartAlbumId = null;
        }
        await loadSmartAlbums();
      } catch (err) {
        showToast(`No se pudo eliminar álbum: ${err.message}`, "warn");
      }
    };

    li.appendChild(selectBtn);
    li.appendChild(delBtn);
    list.appendChild(li);
  }
}

function buildTreeQueryParams() {
  const params = new URLSearchParams({
    page: String(state.page),
    page_size: String(state.pageSize),
  });
  if (state.jobId) params.set("job_id", state.jobId);
  if (state.selectedFolder) params.set("folder", state.selectedFolder);
  if (state.filters?.q?.trim()) params.set("q", state.filters.q.trim());
  if (state.filters?.tags?.trim()) params.set("tags", state.filters.tags.trim());
  if (state.filters?.date_from?.trim()) params.set("date_from", state.filters.date_from.trim());
  if (state.filters?.date_to?.trim()) params.set("date_to", state.filters.date_to.trim());
  if (state.filters?.orientation?.trim()) params.set("orientation", state.filters.orientation.trim());
  return params;
}

async function loadTree() {
  const data = await api(`/api/tree?${buildTreeQueryParams().toString()}`);
  state.totalItems = data.total || 0;
  state.items = data.items || [];
  state.folders = data.folders || [];
  const folderItemSum = state.folders.reduce((acc, f) => acc + Number(f.count || 0), 0);
  state.treeItemCount = Math.max(state.totalItems, folderItemSum);
  updateExportButtonState();
  loadSmartAlbums();

  const renderFolderTree = () => {
    const folderList = $("folder-list");
    if (!folderList) return;
    folderList.innerHTML = "";

    const query = (state.folderFilter || "").trim().toLowerCase();
    const filtered = (state.folders || []).filter((f) =>
      !query || String(f.folder || "").toLowerCase().includes(query)
    );

    if (filtered.length === 0 && (state.folders || []).length > 0) {
      const emptyLi = document.createElement("li");
      emptyLi.className = "muted";
      emptyLi.style.padding = "0.5rem";
      emptyLi.textContent = "Sin carpetas que coincidan con el filtro.";
      folderList.appendChild(emptyLi);
      return;
    }

    const groups = new Map();
    for (const f of filtered) {
      const { groupKey, leafName } = parseFolderHierarchy(f.folder);
      if (!groups.has(groupKey)) {
        groups.set(groupKey, []);
      }
      groups.get(groupKey).push({ ...f, leafName });
    }

    for (const [groupKey, groupItems] of groups.entries()) {
      const isCollapsed = !query && state.collapsedGroups.has(groupKey);
      const groupLi = document.createElement("li");
      groupLi.className = "folder-group";

      const headerBtn = document.createElement("button");
      headerBtn.type = "button";
      headerBtn.className = "folder-group-header";
      headerBtn.setAttribute("aria-expanded", isCollapsed ? "false" : "true");

      const titleWrap = document.createElement("span");
      titleWrap.className = "folder-group-title";
      const chevron = document.createElement("span");
      chevron.className = "folder-group-chevron";
      chevron.textContent = isCollapsed ? "▸" : "▾";
      const titleText = document.createElement("span");
      titleText.textContent = groupKey;
      titleWrap.append(chevron, titleText);

      const groupTotal = groupItems.reduce((acc, item) => acc + Number(item.count || 0), 0);
      const groupCount = document.createElement("span");
      groupCount.className = "folder-count";
      groupCount.textContent = String(groupTotal);

      headerBtn.append(titleWrap, groupCount);

      const subList = document.createElement("ul");
      subList.className = `folder-group-items ${isCollapsed ? "collapsed" : ""}`;
      subList.setAttribute("role", "group");

      headerBtn.onclick = () => {
        if (state.collapsedGroups.has(groupKey)) {
          state.collapsedGroups.delete(groupKey);
        } else {
          state.collapsedGroups.add(groupKey);
        }
        renderFolderTree();
      };

      for (const f of groupItems) {
        const li = document.createElement("li");
        const isActive = state.selectedFolder === f.folder;
        li.className = `folder-item ${isActive ? "active" : ""}`;
        li.dataset.folder = f.folder;
        li.title = f.folder;
        li.setAttribute("role", "treeitem");
        li.setAttribute("aria-selected", isActive ? "true" : "false");
        li.tabIndex = 0;

        const labelSpan = document.createElement("span");
        labelSpan.className = "folder-label";
        labelSpan.textContent = f.leafName;

        const countPill = document.createElement("span");
        countPill.className = "folder-count";
        countPill.textContent = String(f.count);

        const renameBtn = document.createElement("button");
        renameBtn.type = "button";
        renameBtn.className = "btn-inline-rename";
        renameBtn.title = "Renombrar carpeta";
        renameBtn.setAttribute("aria-label", `Renombrar ${f.folder}`);
        renameBtn.textContent = "✏️";

        const selectFolder = () => {
          state.selectedFolder = f.folder;
          state.page = 1;
          loadTree();
        };

        renameBtn.onclick = (e) => {
          e.stopPropagation();
          if (!state.jobId || li.querySelector(".inline-rename-input")) return;
          const input = document.createElement("input");
          input.type = "text";
          input.className = "inline-rename-input";
          input.value = f.folder;
          input.setAttribute("aria-label", `Nuevo nombre para ${f.folder}`);

          const restoreLabel = () => {
            if (input.parentNode === li) {
              li.replaceChild(labelSpan, input);
            }
            countPill.classList.remove("hidden");
            renameBtn.classList.remove("hidden");
          };

          let committed = false;
          const commitRename = async () => {
            if (committed) return;
            committed = true;
            const next = input.value.trim();
            if (!next || next === f.folder) {
              restoreLabel();
              return;
            }
            input.disabled = true;
            try {
              await api("/api/tree/folders/rename", "POST", {
                job_id: state.jobId,
                old_folder: f.folder,
                new_folder: next,
              });
              if (state.selectedFolder === f.folder) {
                state.selectedFolder = next;
              }
              logActivity(`Carpeta renombrada: ${f.folder} -> ${next}`);
              await loadTree();
            } catch (err) {
              showToast(`Error al renombrar carpeta: ${err.message}`, "warn");
              logActivity(`Error al renombrar carpeta: ${err.message}`);
              restoreLabel();
            }
          };

          input.onclick = (ev) => ev.stopPropagation();
          input.onkeydown = (ev) => {
            ev.stopPropagation();
            if (ev.key === "Enter") {
              ev.preventDefault();
              commitRename();
            } else if (ev.key === "Escape") {
              ev.preventDefault();
              committed = true;
              restoreLabel();
            }
          };
          input.onblur = () => commitRename();

          countPill.classList.add("hidden");
          renameBtn.classList.add("hidden");
          li.replaceChild(input, labelSpan);
          input.focus();
          input.setSelectionRange(input.value.length, input.value.length);
        };

        const mergeBtn = document.createElement("button");
        mergeBtn.type = "button";
        mergeBtn.className = "btn-inline-action";
        mergeBtn.title = "Fusionar con...";
        mergeBtn.setAttribute("aria-label", `Fusionar ${f.folder}`);
        mergeBtn.textContent = "🔗";
        mergeBtn.onclick = async (e) => {
          e.stopPropagation();
          if (!state.jobId) return;
          const dest = prompt(`Fusionar '${f.folder}' dentro de:`, "");
          if (!dest || dest === f.folder) return;
          try {
            await api("/api/tree/merge", "POST", {
              job_id: state.jobId,
              from_folders: [f.folder],
              to_folder: dest,
            });
            if (state.selectedFolder === f.folder) state.selectedFolder = dest;
            logActivity(`Carpeta fusionada: ${f.folder} -> ${dest}`);
            await loadTree();
          } catch (err) {
            showToast(`Error al fusionar: ${err.message}`, "warn");
          }
        };

        const splitBtn = document.createElement("button");
        splitBtn.type = "button";
        splitBtn.className = "btn-inline-action";
        splitBtn.title = "Dividir por día o GPS";
        splitBtn.setAttribute("aria-label", `Dividir ${f.folder}`);
        splitBtn.textContent = "✂️";
        splitBtn.onclick = async (e) => {
          e.stopPropagation();
          if (!state.jobId) return;
          const modeRaw = prompt(`Dividir '${f.folder}' por 'day' (día) o 'gps' (ubicación):`, "day");
          if (!modeRaw) return;
          const mode = modeRaw.trim().toLowerCase() === "gps" ? "gps" : "day";
          try {
            const res = await api("/api/tree/split", "POST", {
              job_id: state.jobId,
              folder: f.folder,
              mode,
            });
            logActivity(`Carpeta dividida (${mode}): ${(res.created_folders || []).length} subcarpetas`);
            await loadTree();
          } catch (err) {
            showToast(`Error al dividir: ${err.message}`, "warn");
          }
        };

        li.appendChild(labelSpan);
        li.appendChild(countPill);
        li.appendChild(renameBtn);
        li.appendChild(mergeBtn);
        li.appendChild(splitBtn);
        li.onclick = selectFolder;
        li.onkeydown = (e) => {
          if (e.target && e.target.tagName === "INPUT") return;
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            selectFolder();
          } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            const allItems = Array.from(folderList.querySelectorAll(".folder-item"));
            const idx = allItems.indexOf(li);
            const nextIdx = e.key === "ArrowDown" ? idx + 1 : idx - 1;
            if (nextIdx >= 0 && nextIdx < allItems.length) {
              allItems[nextIdx].focus();
            }
          }
        };
        subList.appendChild(li);
      }

      groupLi.append(headerBtn, subList);
      folderList.appendChild(groupLi);
    }
  };

  state.renderFolderTree = renderFolderTree;
  renderFolderTree();

  $("current-folder-title").textContent = state.selectedFolder || "Todos los elementos";
  if ($("btn-clear-folder-filter")) {
    $("btn-clear-folder-filter").classList.toggle("hidden", !state.selectedFolder);
  }
  $("page-info").textContent = `Página ${state.page} (${state.totalItems} total)`;

  const grid = $("items-grid");
  grid.innerHTML = "";
  if (state.items.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    const h3 = document.createElement("h3");
    h3.textContent = state.jobId
      ? "Esta carpeta está vacía"
      : "Aún no hay elementos escaneados";
    const p = document.createElement("p");
    p.textContent = state.jobId
      ? "Selecciona otra carpeta en el árbol izquierdo para ver sus elementos."
      : "Selecciona tu Carpeta con fotos nuevas y Mi Biblioteca Organizada arriba, y pulsa Organizar Automáticamente.";
    empty.appendChild(h3);
    empty.appendChild(p);
    if (!state.jobId) {
      const note = document.createElement("p");
      note.className = "empty-state-note muted";
      note.textContent = "Tus archivos originales nunca se modifican ni se eliminan.";
      empty.appendChild(note);
    }
    grid.appendChild(empty);
    return;
  }
  for (const item of state.items) {
    const card = document.createElement("div");
    card.className = "item-card";
    card.setAttribute("role", "listitem");
    card.tabIndex = 0;

    const img = document.createElement("img");
    img.src = `/api/thumbnails/${encodeURIComponent(item.id)}`;
    img.loading = "lazy";
    img.alt = item.target_filename || "";

    const nameEl = document.createElement("div");
    nameEl.className = "item-name";
    nameEl.textContent = item.target_filename || "";

    card.appendChild(img);
    card.appendChild(nameEl);
    card.onclick = () => showPreview(item);
    card.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        showPreview(item);
      }
    };
    grid.appendChild(card);
  }
}

function showPreview(item) {
  const pane = $("preview-pane");
  if (pane) {
    pane.classList.remove("hidden");
  }
  const box = $("preview-box");
  box.innerHTML = "";

  const img = document.createElement("img");
  img.className = "preview-img";
  img.src = `/api/thumbnails/${encodeURIComponent(item.id)}`;
  img.alt = item.target_filename || "Vista previa";

  const dl = document.createElement("dl");
  dl.className = "meta-list";
  const fields = [
    ["Archivo destino", item.target_filename || ""],
    ["Carpeta", item.target_folder || ""],
    ["Fecha", item.captured_at || "Sin fecha"],
    ["Ubicación", item.location_label || "N/A"],
    ["Estado", item.export_state || ""],
  ];
  for (const [label, value] of fields) {
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = value;
    dl.appendChild(dt);
    dl.appendChild(dd);
  }

  box.appendChild(img);
  box.appendChild(dl);
}

function bindEvents() {
  document.addEventListener("click", (e) => {
    for (const menuId of ["ai-menu", "more-options-menu", "incremental-options", "activity-log-panel"]) {
      const menu = $(menuId);
      if (menu && menu.open && !menu.contains(e.target)) {
        menu.open = false;
      }
    }
  });

  document.querySelectorAll(".dropdown-menu .menu-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const parentMenu = btn.closest("details.dropdown-menu");
      if (parentMenu) parentMenu.open = false;
    });
  });

  const themeBtn = $("btn-theme");
  if (themeBtn) {
    themeBtn.onclick = () => {
      const root = document.documentElement;
      const isLight = root.getAttribute("data-theme") === "light";
      if (isLight) {
        root.removeAttribute("data-theme");
      } else {
        root.setAttribute("data-theme", "light");
      }
    };
  }

  const syncChecks = (src, dst) => {
    if (src && dst) {
      src.onchange = () => {
        dst.checked = src.checked;
      };
    }
  };
  syncChecks($("solo-primer-lote"), $("chk-solo-lote-adv"));
  syncChecks($("chk-solo-lote-adv"), $("solo-primer-lote"));

  const browseFolder = async (inputId) => {
    const input = $(inputId);
    const res = await api("/api/browse-folder", "POST", {
      initial_dir: input.value.trim() || null,
    });
    if (res.path) {
      input.value = res.path;
    }
  };

  if ($("btn-browse-source")) {
    $("btn-browse-source").onclick = () => browseFolder("source-dir");
  }
  if ($("btn-browse-dest")) {
    $("btn-browse-dest").onclick = () => browseFolder("dest-dir");
  }

  $("btn-start").onclick = async () => {
    const source_dir = $("source-dir").value.trim();
    const dest_dir = $("dest-dir").value.trim();
    if (!source_dir || !dest_dir) {
      return showToast("Indica tu Carpeta con fotos nuevas y Mi Biblioteca Organizada.", "warn");
    }
    const { batch_size, solo_primer_lote } = getBatchOptions();
    const restore = setActionBusy("btn-start", "Organizando...");
    $("progress-stage").textContent = "Estado: Iniciando organización...";
    logActivity(`Iniciando organización (${solo_primer_lote ? "modo prueba" : "completa"})`);
    const timeGapEl = $("time-gap-hours");
    const gpsDistEl = $("gps-distance-km");
    const time_gap_hours = timeGapEl ? Math.max(0.5, Number(timeGapEl.value) || 4) : 4;
    const gps_distance_km = gpsDistEl ? Math.max(1, Number(gpsDistEl.value) || 25) : 25;
    const incremental_mode = Boolean($("incremental-mode")?.checked || $("delta-mode")?.checked);
    const master_index_path = $("master-index-path")?.value.trim() || null;
    try {
      const snap = await api("/api/scan/start", "POST", {
        source_dir,
        dest_dir,
        batch_size,
        solo_primer_lote,
        time_gap_hours,
        gps_distance_km,
        incremental_mode,
        incremental: incremental_mode,
        master_index_path,
      });
      updateProgressUI(snap);
      connectSSE();
    } catch (err) {
      showToast(`Error al iniciar: ${err.message}`, "warn");
      logActivity(`Error al iniciar: ${err.message}`);
    } finally {
      restore();
    }
  };

  if ($("btn-pause")) {
    $("btn-pause").onclick = async () => updateProgressUI(await api("/api/scan/pause", "POST", {}));
  }
  if ($("btn-resume")) {
    $("btn-resume").onclick = async () => updateProgressUI(await api("/api/scan/resume", "POST", {}));
  }

  $("btn-prev-page").onclick = () => {
    if (state.page > 1) {
      state.page -= 1;
      loadTree();
    }
  };
  $("btn-next-page").onclick = () => {
    if (state.page * state.pageSize < state.totalItems) {
      state.page += 1;
      loadTree();
    }
  };

  const setTreeMutationBusy = (folderName, activeBtnId, busyText) => {
    const treeBtnIds = ["btn-rename-folder", "btn-merge-folder", "btn-split-folder", "btn-create-folder"];
    const originals = {};
    for (const id of treeBtnIds) {
      const el = $(id);
      if (!el) continue;
      originals[id] = el.textContent;
      el.disabled = true;
      if (id === activeBtnId && busyText) {
        el.innerHTML = `<span class="spinner" aria-hidden="true"></span> ${busyText}`;
      }
    }
    const nodeEl =
      Array.from(document.querySelectorAll(".folder-item")).find(
        (el) => el.dataset.folder === folderName
      ) || document.querySelector(".folder-item.active");
    if (nodeEl) {
      nodeEl.classList.add("is-loading");
      nodeEl.setAttribute("aria-busy", "true");
    }
    return () => {
      if (nodeEl) {
        nodeEl.classList.remove("is-loading");
        nodeEl.removeAttribute("aria-busy");
      }
      for (const id of treeBtnIds) {
        const el = $(id);
        if (!el) continue;
        el.disabled = false;
        if (originals[id] !== undefined) {
          el.textContent = originals[id];
        }
      }
    };
  };

  $("btn-rename-folder").onclick = async () => {
    if (!state.jobId || !state.selectedFolder) return;
    const next = prompt("Nuevo nombre de carpeta:", state.selectedFolder);
    if (!next) return;
    const restore = setTreeMutationBusy(state.selectedFolder, "btn-rename-folder", "Renombrando...");
    try {
      await api("/api/tree/folders/rename", "POST", {
        job_id: state.jobId,
        old_folder: state.selectedFolder,
        new_folder: next,
      });
      state.selectedFolder = next;
      await loadTree();
    } catch (err) {
      showToast(`Error al renombrar carpeta: ${err.message}`, "warn");
      logActivity(`Error al renombrar carpeta: ${err.message}`);
    } finally {
      restore();
    }
  };

  $("btn-merge-folder").onclick = async () => {
    if (!state.jobId || !state.selectedFolder) return;
    const dest = prompt(`Fusionar '${state.selectedFolder}' dentro de:`, "");
    if (!dest) return;
    const restore = setTreeMutationBusy(state.selectedFolder, "btn-merge-folder", "Fusionando...");
    try {
      await api("/api/tree/folders/merge", "POST", {
        job_id: state.jobId,
        from_folder: state.selectedFolder,
        to_folder: dest,
      });
      state.selectedFolder = dest;
      await loadTree();
    } catch (err) {
      showToast(`Error al fusionar carpeta: ${err.message}`, "warn");
      logActivity(`Error al fusionar carpeta: ${err.message}`);
    } finally {
      restore();
    }
  };

  const splitFolderBtn = $("btn-split-folder");
  if (splitFolderBtn) {
    splitFolderBtn.onclick = async () => {
      if (!state.jobId || !state.selectedFolder) return;
      const modeRaw = prompt(`Dividir '${state.selectedFolder}' por 'day' o 'gps':`, "day");
      if (!modeRaw) return;
      const mode = modeRaw.trim().toLowerCase() === "gps" ? "gps" : "day";
      const restore = setTreeMutationBusy(state.selectedFolder, "btn-split-folder", "Dividiendo...");
      try {
        await api("/api/tree/split", "POST", {
          job_id: state.jobId,
          folder: state.selectedFolder,
          mode,
        });
        await loadTree();
      } catch (err) {
        showToast(`Error al dividir carpeta: ${err.message}`, "warn");
      } finally {
        restore();
      }
    };
  }

  const reclusterBtn = $("btn-recluster-tree");
  if (reclusterBtn) {
    reclusterBtn.onclick = async () => {
      if (!state.jobId) return;
      const hours = Number($("recluster-hours")?.value || 24);
      const separate = Boolean($("recluster-separate")?.checked ?? true);
      const preserve = Boolean($("recluster-preserve")?.checked ?? true);
      reclusterBtn.disabled = true;
      try {
        const res = await api("/api/tree/recluster", "POST", {
          job_id: state.jobId,
          time_gap_hours: hours,
          separate_captures: separate,
          preserve_manual: preserve,
        });
        showToast(`Árbol regenerado (${res.reclustered} reclasificadas, ${res.preserved_manual} manuales)`, "ok");
        await loadTree();
      } catch (err) {
        showToast(`Error al regenerar árbol: ${err.message}`, "warn");
      } finally {
        reclusterBtn.disabled = false;
      }
    };
  }

  $("btn-create-folder").onclick = async () => {
    if (!state.jobId) return;
    const folder = prompt("Nombre de la nueva carpeta:", "01_Recuerdos/2024/2024-01 - Nuevo");
    if (!folder) return;
    const restore = setTreeMutationBusy(state.selectedFolder, "btn-create-folder", "Creando...");
    try {
      await api("/api/tree/folders/create", "POST", { job_id: state.jobId, folder });
      await loadTree();
    } catch (err) {
      showToast(`Error al crear carpeta: ${err.message}`, "warn");
      logActivity(`Error al crear carpeta: ${err.message}`);
    } finally {
      restore();
    }
  };

  async function loadPeople() {
    const list = $("people-list");
    if (!list) return;
    try {
      const data = await api("/api/people");
      const people = Array.isArray(data.people) ? data.people : [];
      list.innerHTML = "";
      if (people.length === 0) {
        const empty = document.createElement("span");
        empty.className = "muted";
        empty.style.fontSize = "0.82rem";
        empty.textContent = "Sin personas clave registradas.";
        list.appendChild(empty);
        return;
      }
      for (const p of people) {
        const chip = document.createElement("div");
        chip.className = "person-chip";
        chip.style.cssText = "display:inline-flex;align-items:center;gap:0.4rem;padding:0.25rem 0.5rem;border:1px solid var(--border, #334155);border-radius:6px;";
        if (p.url) {
          const img = document.createElement("img");
          img.src = p.url;
          img.alt = p.label || "Persona";
          img.style.cssText = "width:28px;height:28px;object-fit:cover;border-radius:4px;";
          chip.appendChild(img);
        }
        const lbl = document.createElement("span");
        lbl.textContent = p.label || p.id;
        const del = document.createElement("button");
        del.type = "button";
        del.className = "btn small";
        del.textContent = "×";
        del.title = `Eliminar ${p.label || p.id}`;
        del.onclick = async () => {
          try {
            await api(`/api/people/${encodeURIComponent(p.id)}`, "DELETE");
            logActivity(`Persona clave eliminada: ${p.label || p.id}`);
            await loadPeople();
          } catch (err) {
            showToast(`Error al eliminar persona: ${err.message}`, "warn");
          }
        };
        chip.append(lbl, del);
        list.appendChild(chip);
      }
    } catch (err) {
      logActivity(`Error cargando personas clave: ${err.message}`);
    }
  }

  if ($("btn-add-person")) {
    $("btn-add-person").onclick = async () => {
      const label = ($("person-label")?.value || "").trim();
      const fileInput = $("person-file");
      const file = fileInput?.files?.[0];
      if (!label) return showToast("Escribe una etiqueta para la persona (ej. Mamá).", "warn");
      if (!file) return showToast("Selecciona una foto de referencia.", "warn");
      const fd = new FormData();
      fd.append("label", label);
      fd.append("file", file);
      try {
        const res = await fetch("/api/people", { method: "POST", body: fd });
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          throw new Error(err.detail || "Error al subir foto");
        }
        if ($("person-label")) $("person-label").value = "";
        if (fileInput) fileInput.value = "";
        logActivity(`Persona clave agregada: ${label}`);
        await loadPeople();
      } catch (err) {
        showToast(`Error al agregar persona: ${err.message}`, "warn");
        logActivity(`Error al agregar persona clave: ${err.message}`);
      }
    };
  }

  async function loadFaceClusters() {
    const grid = $("face-clusters-grid");
    if (!grid) return;
    try {
      const data = await api("/api/faces/clusters");
      const all = Array.isArray(data.clusters) ? data.clusters : [];
      const top25 = all.filter((c) => !c.ignored).slice(0, 25);
      grid.innerHTML = "";
      if (top25.length === 0) {
        const empty = document.createElement("span");
        empty.className = "muted";
        empty.style.fontSize = "0.82rem";
        empty.textContent = "Sin rostros frecuentes detectados aún.";
        grid.appendChild(empty);
        return;
      }
      for (const c of top25) {
        const card = document.createElement("div");
        card.className = "face-cluster-card";

        const img = document.createElement("img");
        img.src = c.url || `/api/faces/clusters/${encodeURIComponent(c.cluster_id)}/image`;
        img.alt = c.label || c.cluster_id;
        img.className = "face-cluster-thumb";

        const meta = document.createElement("div");
        meta.className = "face-cluster-meta";
        meta.textContent = `${c.count || 0} fotos`;

        const input = document.createElement("input");
        input.type = "text";
        input.className = "face-cluster-input";
        input.placeholder = "Ej. Yo (ancla) o Mamá";
        input.value = c.label || "";

        const actions = document.createElement("div");
        actions.className = "face-cluster-actions";

        const saveBtn = document.createElement("button");
        saveBtn.type = "button";
        saveBtn.className = "btn primary small";
        saveBtn.textContent = "Guardar";
        saveBtn.onclick = async () => {
          try {
            await api(`/api/faces/clusters/${encodeURIComponent(c.cluster_id)}`, "POST", {
              label: input.value.trim(),
            });
            logActivity(`Rostro guardado en lista blanca: ${input.value.trim() || c.cluster_id}`);
            await loadFaceClusters();
          } catch (err) {
            showToast(`Error al guardar rostro: ${err.message}`, "warn");
          }
        };

        const ignoreBtn = document.createElement("button");
        ignoreBtn.type = "button";
        ignoreBtn.className = "btn secondary small";
        ignoreBtn.textContent = "Ignorar";
        ignoreBtn.onclick = async () => {
          try {
            await api(`/api/faces/clusters/${encodeURIComponent(c.cluster_id)}`, "POST", {
              ignored: true,
            });
            logActivity(`Rostro ignorado: ${c.cluster_id}`);
            await loadFaceClusters();
          } catch (err) {
            showToast(`Error al ignorar rostro: ${err.message}`, "warn");
          }
        };

        actions.append(saveBtn, ignoreBtn);
        card.append(img, meta, input, actions);
        grid.appendChild(card);
      }
    } catch (err) {
      logActivity(`Error cargando rostros frecuentes: ${err.message}`);
    }
  }

  if ($("btn-discover-faces")) {
    $("btn-discover-faces").onclick = async () => {
      const statusEl = $("faces-discover-status");
      const btn = $("btn-discover-faces");
      try {
        btn.disabled = true;
        if (statusEl) statusEl.textContent = "Analizando rostros en fotos escaneadas...";
        await api("/api/faces/discover", "POST", { job_id: state.jobId || null });
        for (let i = 0; i < 120; i += 1) {
          await new Promise((r) => setTimeout(r, 350));
          const st = await api("/api/faces/discover/status");
          if (statusEl) {
            statusEl.textContent = `Procesadas ${st.processed || 0}/${st.total || 0} fotos · ${st.clusters_found || 0} grupos`;
          }
          if (st.status !== "running") break;
        }
        await loadFaceClusters();
      } catch (err) {
        if (statusEl) statusEl.textContent = `Error: ${err.message}`;
        showToast(`Error al detectar rostros: ${err.message}`, "warn");
      } finally {
        btn.disabled = false;
      }
    };
  }

  $("btn-settings").onclick = async () => {
    const cfg = await api("/api/settings");
    $("cfg-exiftool").value = cfg.exiftool_path || "";
    $("cfg-ffmpeg").value = cfg.ffmpeg_path || "";
    $("cfg-antigravity-cli").value = cfg.antigravity_cli || "agy";
    $("cfg-antigravity-model").value = cfg.model || "gemini-4-hydrogen-medium";
    await loadPeople();
    await loadFaceClusters();
    $("settings-modal").showModal();
  };

  $("btn-close-settings").onclick = () => $("settings-modal").close();

  $("settings-form").onsubmit = async (e) => {
    e.preventDefault();
    const res = await api("/api/settings", "POST", {
      exiftool_path: $("cfg-exiftool").value,
      ffmpeg_path: $("cfg-ffmpeg").value,
      antigravity_cli: $("cfg-antigravity-cli").value,
      model: $("cfg-antigravity-model").value,
    });
    $("settings-modal").close();
    if (res && res.warning) {
      showToast(res.warning, "warn");
      logActivity(res.warning);
    }
    await refreshHealth();
  };

  if ($("btn-ai-cancel-run")) {
    $("btn-ai-cancel-run").onclick = async () => {
      try {
        await api("/api/ai/cancel", "POST", {});
        logActivity("Cancelando proceso de IA...");
      } catch (err) {
        showToast(`No se pudo cancelar IA: ${err.message}`, "warn");
      }
    };
  }

  if ($("btn-ai-regenerate")) {
    $("btn-ai-regenerate").onclick = async () => {
      if (!state.jobId) return showToast("Primero ejecuta Organizar Automáticamente.", "warn");
      const restore = setActionBusy("btn-ai-regenerate", "Regenerando nombres con IA...");
      if ($("btn-ai-cancel-run")) $("btn-ai-cancel-run").classList.remove("hidden");
      $("progress-stage").textContent = "Estado: Regenerando nombres con IA...";
      logActivity("Regenerando nombres de carpetas con IA...");
      try {
        const res = await api("/api/ai/regenerate", "POST", { job_id: state.jobId });
        const engine = res.engine || res.model || "Fallback local";
        const msg = res.cancelled
          ? `Regeneración cancelada (${res.updated_folders || 0} carpetas actualizadas).`
          : `Nombres actualizados (${res.updated_folders || 0} carpetas) usando ${engine}.`;
        $("progress-stage").textContent = `Estado: ${msg}`;
        showToast(msg, res.cancelled ? "warn" : "ok");
        logActivity(msg);
        if (res.error_reason) {
          logActivity(`Motivo fallo agy: ${res.error_reason}`);
        }
        await loadTree();
      } catch (err) {
        showToast(`Error al regenerar nombres: ${err.message}`, "warn");
        logActivity(`Error al regenerar nombres: ${err.message}`);
      } finally {
        if ($("btn-ai-cancel-run")) $("btn-ai-cancel-run").classList.add("hidden");
        restore();
      }
    };
  }

  let currentAiSuggestions = [];

  function renderAiSuggestions(suggestions, engine) {
    const panel = $("ai-optimizer-panel");
    const list = $("ai-suggestions-list");
    const engineEl = $("ai-optimizer-engine");
    if (!panel || !list) return;
    currentAiSuggestions = Array.isArray(suggestions) ? suggestions : [];
    if (engineEl) {
      engineEl.textContent = engine ? `Motor: ${engine}` : "";
    }
    list.innerHTML = "";
    if (currentAiSuggestions.length === 0) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "No se detectaron cambios estructurales necesarios en el árbol actual.";
      list.appendChild(empty);
    } else {
      currentAiSuggestions.forEach((s, idx) => {
        const row = document.createElement("label");
        row.className = "ai-suggestion-item";
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = true;
        chk.dataset.idx = String(idx);

        const img = document.createElement("img");
        img.className = "ai-suggestion-thumb";
        img.alt = "Vista previa";
        if (s.thumb_url) {
          img.src = s.thumb_url;
        } else if (s.thumb_item_id) {
          img.src = `/api/thumbnails/${encodeURIComponent(s.thumb_item_id)}`;
        }
        img.onerror = () => {
          img.style.display = "none";
        };

        const body = document.createElement("div");
        body.className = "ai-suggestion-body";
        const beforeTxt = Array.isArray(s.before) ? s.before.join(" + ") : String(s.before || "");
        const afterTxt = Array.isArray(s.after) ? s.after.join(" | ") : String(s.after || "");
        const title = document.createElement("div");
        title.className = "ai-suggestion-diff";
        title.textContent = `[${String(s.type || "").toUpperCase()}] ${beforeTxt} -> ${afterTxt}`;
        const reason = document.createElement("div");
        reason.className = "ai-suggestion-reason muted";
        reason.textContent = s.reason || "";
        body.append(title, reason);

        row.append(chk, img, body);
        list.appendChild(row);
      });
    }
    panel.classList.remove("hidden");
  }

  if ($("btn-ai-close-panel")) {
    $("btn-ai-close-panel").onclick = () => {
      if ($("ai-optimizer-panel")) $("ai-optimizer-panel").classList.add("hidden");
    };
  }

  if ($("btn-ai-optimize")) {
    $("btn-ai-optimize").onclick = async () => {
      if (!state.jobId) return showToast("Primero ejecuta Organizar Automáticamente.", "warn");
      const restore = setActionBusy("btn-ai-optimize", "Analizando árbol con IA...");
      $("progress-stage").textContent = "Estado: Analizando árbol con IA...";
      logActivity("Analizando estructura y miniaturas con IA...");
      try {
        const res = await api("/api/tree/ai-suggestions", "POST", { job_id: state.jobId });
        const engineLabel = res.engine || "Fallback local";
        renderAiSuggestions(res.suggestions || [], engineLabel);
        const count = (res.suggestions || []).length;
        const msg = `Análisis completado (${count} sugerencias · ${engineLabel}).`;
        $("progress-stage").textContent = `Estado: ${msg}`;
        showToast(msg, engineLabel.toLowerCase().includes("fallback") ? "warn" : "ok");
        logActivity(msg);
        if (res.error_reason) {
          logActivity(`Motivo fallo agy: ${res.error_reason}`);
        }
      } catch (err) {
        showToast(`Error al analizar árbol: ${err.message}`, "warn");
        logActivity(`Error al analizar árbol: ${err.message}`);
      } finally {
        restore();
      }
    };
  }

  if ($("btn-ai-apply-suggestions")) {
    $("btn-ai-apply-suggestions").onclick = async () => {
      if (!state.jobId) return;
      const list = $("ai-suggestions-list");
      const selected = [];
      if (list) {
        for (const chk of list.querySelectorAll('input[type="checkbox"]:checked')) {
          const idx = Number(chk.dataset.idx);
          if (!Number.isNaN(idx) && currentAiSuggestions[idx]) {
            selected.push(currentAiSuggestions[idx]);
          }
        }
      }
      if (selected.length === 0) {
        return showToast("Selecciona al menos una sugerencia.", "warn");
      }
      const btn = $("btn-ai-apply-suggestions");
      btn.disabled = true;
      try {
        const res = await api("/api/tree/apply-suggestions", "POST", {
          job_id: state.jobId,
          suggestions: selected,
        });
        showToast(`Aplicadas ${res.applied || selected.length} sugerencias al árbol.`, "ok");
        logActivity(`Sugerencias aplicadas: ${res.applied || selected.length}`);
        if ($("ai-optimizer-panel")) $("ai-optimizer-panel").classList.add("hidden");
        await loadTree();
      } catch (err) {
        showToast(`Error al aplicar sugerencias: ${err.message}`, "warn");
      } finally {
        btn.disabled = false;
      }
    };
  }

  async function runAiDebate(isResume) {
    if (!state.jobId) return showToast("Primero ejecuta Organizar Automáticamente.", "warn");
    const btnId = isResume ? "btn-ai-debate-resume" : "btn-ai-debate";
    const restore = setActionBusy(btnId, isResume ? "Reanudando Debate IA..." : "Ejecutando Debate IA...");
    const progEl = $("ai-debate-progress");
    $("progress-stage").textContent = "Estado: Debate IA (Curador y Auditor) en progreso...";
    logActivity(isResume ? "Reanudando Debate IA desde carpetas pendientes..." : "Iniciando Debate IA (2 Agentes)...");
    try {
      const res = await api("/api/tree/ai-debate", "POST", {
        job_id: state.jobId,
        resume: Boolean(isResume),
      });
      const label =
        res.progress_label || `${res.completed_folders || 0}/${res.total_folders || 0} carpetas listas`;
      if (progEl) {
        progEl.textContent = label;
        progEl.classList.remove("hidden");
      }
      const resumeBtn = $("btn-ai-debate-resume");
      if (resumeBtn) {
        resumeBtn.disabled = !res.paused;
      }
      if (res.paused) {
        const msg = `Debate IA en pausa (${label}): ${res.pause_reason || "límite de cuota/autenticación"}`;
        $("progress-stage").textContent = `Estado: ${msg}`;
        showToast(msg, "warn");
        logActivity(msg);
      } else {
        const msg = `Debate IA completado (${label}).`;
        $("progress-stage").textContent = `Estado: ${msg}`;
        showToast(msg, "ok");
        logActivity(msg);
      }
      await loadTree();
    } catch (err) {
      showToast(`Error en Debate IA: ${err.message}`, "warn");
      logActivity(`Error en Debate IA: ${err.message}`);
    } finally {
      restore();
    }
  }

  if ($("btn-ai-debate")) {
    $("btn-ai-debate").onclick = () => runAiDebate(false);
  }
  if ($("btn-ai-debate-resume")) {
    $("btn-ai-debate-resume").onclick = () => runAiDebate(true);
  }

  if ($("btn-export-plan")) {
    $("btn-export-plan").onclick = async () => {
      if (!state.jobId) return showToast("Primero ejecuta Organizar Automáticamente.", "warn");
      const restore = setActionBusy("btn-export-plan", "Exportando plan...");
      try {
        const res = await api("/api/tree/plan/export", "POST", { job_id: state.jobId });
        if (res && res.plan) {
          const blob = new Blob([JSON.stringify(res.plan, null, 2)], { type: "application/json" });
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = "_cronofotos_plan.json";
          document.body.appendChild(a);
          a.click();
          a.remove();
          URL.revokeObjectURL(url);
        }
        const msg = `Plan exportado en ${res.plan_path || "_cronofotos_plan.json"}`;
        showToast(msg, "ok");
        logActivity(msg);
      } catch (err) {
        showToast(`Error al exportar plan: ${err.message}`, "warn");
      } finally {
        restore();
      }
    };
  }

  if ($("btn-import-plan") && $("import-plan-file")) {
    $("btn-import-plan").onclick = () => {
      if (!state.jobId) return showToast("Primero ejecuta Organizar Automáticamente.", "warn");
      $("import-plan-file").click();
    };
    $("import-plan-file").onchange = async (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      try {
        const raw = await file.text();
        const plan = JSON.parse(raw);
        const res = await api("/api/tree/plan/import", "POST", {
          job_id: state.jobId,
          plan,
        });
        showToast(
          `Plan importado (${res.updated_items || 0} archivos, ${res.folders_synced || 0} carpetas).`,
          "ok"
        );
        logActivity(`Plan importado desde ${file.name}`);
        await loadTree();
      } catch (err) {
        showToast(`Error al importar plan: ${err.message}`, "warn");
      } finally {
        ev.target.value = "";
      }
    };
  }

  if ($("btn-ai-classify")) {
    $("btn-ai-classify").onclick = async () => {
      if (!state.jobId || state.items.length === 0) return;
      const ids = state.items.map((it) => it.id);
      const { batch_size, solo_primer_lote } = getBatchOptions();
      const preview = await api("/api/ai/classify", "POST", {
        job_id: state.jobId,
        item_ids: ids,
        confirmed: false,
        batch_size,
        solo_primer_lote,
      });
      $("ai-confirm-text").textContent =
        `Se enviarán ${preview.item_count} elementos en lotes de ${batch_size} al modelo ${preview.model}. ¿Continuar?`;
      $("ai-confirm-modal").showModal();
    };
  }

  $("btn-ai-cancel").onclick = async () => {
    try {
      await api("/api/ai/cancel", "POST", {});
    } catch {
      // ignore if idle
    }
    $("ai-confirm-modal").close();
  };
  $("btn-ai-confirm").onclick = async () => {
    const btn = $("btn-ai-confirm");
    const originalHtml = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner" aria-hidden="true"></span> Clasificando...';
    try {
      const ids = state.items.map((it) => it.id);
      const { batch_size, solo_primer_lote } = getBatchOptions();
      const res = await api("/api/ai/classify", "POST", {
        job_id: state.jobId,
        item_ids: ids,
        confirmed: true,
        batch_size,
        solo_primer_lote,
      });
      $("ai-confirm-modal").close();
      if (Array.isArray(res.batches)) {
        renderBatches(res.batches);
      }
      await loadTree();
    } catch (err) {
      showToast(`Error al clasificar con IA: ${err.message}`, "warn");
      logActivity(`Error al clasificar con IA: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.innerHTML = originalHtml;
    }
  };

  if ($("incremental-mode") && $("delta-mode")) {
    $("incremental-mode").onchange = () => {
      $("delta-mode").checked = $("incremental-mode").checked;
    };
    $("delta-mode").onchange = () => {
      $("incremental-mode").checked = $("delta-mode").checked;
    };
  }

  if ($("btn-refine-tree")) {
    $("btn-refine-tree").onclick = async () => {
      const destDir = $("dest-dir")?.value.trim() || null;
      if (!state.jobId && !destDir) {
        return showToast("Indica Mi Biblioteca Organizada o ejecuta un trabajo previo.", "warn");
      }
      if (!confirm("¿Refinar en sitio el árbol ya exportado usando _cronofotos_plan.json?")) return;
      const restore = setActionBusy("btn-refine-tree", "Refinando árbol...");
      logActivity("Iniciando refinamiento en sitio del árbol ya exportado...");
      try {
        const res = await api("/api/tree/refine", "POST", {
          job_id: state.jobId || null,
          dest_dir: destDir,
        });
        const msg = `Árbol refinado en sitio: ${res.moved || 0} archivos reubicados, ${res.removed_empty_dirs || 0} carpetas vacías eliminadas.`;
        showToast(msg, "ok");
        logActivity(msg);
        if (state.jobId) {
          await loadTree();
        }
      } catch (err) {
        showToast(`Error al refinar árbol: ${err.message}`, "warn");
        logActivity(`Error al refinar árbol: ${err.message}`);
      } finally {
        restore();
      }
    };
  }

  $("btn-export").onclick = async () => {
    if (!state.jobId) return showToast("Primero ejecuta Organizar Automáticamente.", "warn");
    if (!confirm("¿Aplicar y Exportar Árbol al directorio destino?")) return;
    const { batch_size, solo_primer_lote } = getBatchOptions();
    const incremental_mode = Boolean($("incremental-mode")?.checked || $("delta-mode")?.checked);
    const master_index_path = $("master-index-path")?.value.trim() || null;
    const restore = setActionBusy("btn-export", "Exportando archivos...");
    $("progress-stage").textContent = "Estado: Exportando archivos...";
    logActivity("Iniciando exportación física al directorio destino...");
    try {
      const res = await api("/api/export", "POST", {
        job_id: state.jobId,
        batch_size,
        solo_primer_lote,
        incremental_mode,
        incremental: incremental_mode,
        master_index_path,
      });
      if (Array.isArray(res.batches)) {
        renderBatches(res.batches);
      }
      const exportedBytes = Number(res.exported_bytes || 0);
      const gbVal = (exportedBytes / (1024 ** 3)).toFixed(2);
      const mbVal = (exportedBytes / (1024 ** 2)).toFixed(1);
      const sizeText = exportedBytes >= 1024 ** 3 ? `${gbVal} GB (${exportedBytes} bytes)` : `${mbVal} MB (${exportedBytes} bytes)`;
      const msg = `Exportación completa: ${res.exported} archivos exportados · ${sizeText} · ${res.sidecars_merged || 0} con sidecar .json, ${res.duplicates} duplicados, ${res.skipped} omitidos.`;
      $("progress-stage").textContent = `Estado: ${msg}`;
      showToast(msg, "ok");
      const toastEl = $("result-toast");
      if (toastEl) {
        const openBtn = document.createElement("button");
        openBtn.type = "button";
        openBtn.className = "btn small secondary";
        openBtn.style.marginLeft = "0.75rem";
        openBtn.textContent = "Abrir carpeta en Explorador";
        openBtn.onclick = () => $("btn-open-dest")?.click();
        toastEl.appendChild(openBtn);
      }
      logActivity(msg);
      if ($("btn-open-dest")) {
        $("btn-open-dest").classList.remove("hidden");
      }
      await loadTree();
    } catch (err) {
      showToast(`Error al exportar: ${err.message}`, "warn");
      logActivity(`Error al exportar: ${err.message}`);
    } finally {
      restore();
    }
  };

  if ($("btn-close-preview")) {
    $("btn-close-preview").onclick = () => {
      $("preview-pane")?.classList.add("hidden");
    };
  }

  if ($("folder-filter-input")) {
    $("folder-filter-input").addEventListener("input", (e) => {
      state.folderFilter = e.target.value || "";
      if (typeof state.renderFolderTree === "function") {
        state.renderFolderTree();
      }
    });
  }

  const resizer = $("workspace-resizer");
  const workspaceEl = document.querySelector(".workspace");
  if (resizer && workspaceEl) {
    let isResizing = false;

    const updateTreeWidth = (clientX) => {
      const rect = workspaceEl.getBoundingClientRect();
      const nextWidth = Math.max(220, Math.min(640, Math.round(clientX - rect.left)));
      workspaceEl.style.setProperty("--tree-width", `${nextWidth}px`);
    };

    const stopResize = () => {
      if (!isResizing) return;
      isResizing = false;
      resizer.classList.remove("dragging");
      document.body.style.userSelect = "";
      document.body.style.cursor = "";
    };

    resizer.addEventListener("pointerdown", (e) => {
      isResizing = true;
      resizer.classList.add("dragging");
      document.body.style.userSelect = "none";
      document.body.style.cursor = "col-resize";
      e.preventDefault();
    });

    window.addEventListener("pointermove", (e) => {
      if (!isResizing) return;
      updateTreeWidth(e.clientX);
    });

    window.addEventListener("pointerup", stopResize);

    resizer.addEventListener("keydown", (e) => {
      const current = parseInt(getComputedStyle(workspaceEl).getPropertyValue("--tree-width"), 10) || 360;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        workspaceEl.style.setProperty("--tree-width", `${Math.max(220, current - 20)}px`);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        workspaceEl.style.setProperty("--tree-width", `${Math.min(640, current + 20)}px`);
      }
    });
  }

  if ($("btn-clear-folder-filter")) {
    $("btn-clear-folder-filter").onclick = () => {
      state.selectedFolder = null;
      state.page = 1;
      loadTree();
    };
  }

  const scheduleDebouncedSearch = () => {
    if (state.searchDebounceTimer) {
      clearTimeout(state.searchDebounceTimer);
    }
    state.searchDebounceTimer = setTimeout(() => {
      state.page = 1;
      state.activeSmartAlbumId = null;
      syncFilterUI();
      loadTree();
    }, 250);
  };

  if ($("filter-search")) {
    $("filter-search").addEventListener("input", (e) => {
      state.filters.q = e.target.value || "";
      scheduleDebouncedSearch();
    });
  }

  if ($("filter-tags")) {
    $("filter-tags").addEventListener("input", (e) => {
      state.filters.tags = e.target.value || "";
      scheduleDebouncedSearch();
    });
  }

  if ($("filter-date-from")) {
    $("filter-date-from").addEventListener("change", (e) => {
      state.filters.date_from = e.target.value || "";
      state.activeSmartAlbumId = null;
      state.page = 1;
      syncFilterUI();
      loadTree();
    });
  }

  if ($("filter-date-to")) {
    $("filter-date-to").addEventListener("change", (e) => {
      state.filters.date_to = e.target.value || "";
      state.activeSmartAlbumId = null;
      state.page = 1;
      syncFilterUI();
      loadTree();
    });
  }

  document.querySelectorAll(".chip[data-filter-orientation]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const val = btn.dataset.filterOrientation || "";
      state.filters.orientation = state.filters.orientation === val ? "" : val;
      state.activeSmartAlbumId = null;
      state.page = 1;
      syncFilterUI();
      loadTree();
    });
  });

  document.querySelectorAll(".chip[data-filter-tag]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tag = String(btn.dataset.filterTag || "").trim();
      const parts = String(state.filters.tags || "")
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      const idx = parts.findIndex((t) => t.toLowerCase() === tag.toLowerCase());
      if (idx >= 0) {
        parts.splice(idx, 1);
      } else if (tag) {
        parts.push(tag);
      }
      state.filters.tags = parts.join(",");
      state.activeSmartAlbumId = null;
      state.page = 1;
      syncFilterUI();
      loadTree();
    });
  });

  document.querySelectorAll(".chip[data-filter-date-preset='this_year']").forEach((btn) => {
    btn.addEventListener("click", () => {
      const year = String(new Date().getFullYear());
      const start = `${year}-01-01`;
      const end = `${year}-12-31`;
      if (state.filters.date_from === start && state.filters.date_to === end) {
        state.filters.date_from = "";
        state.filters.date_to = "";
      } else {
        state.filters.date_from = start;
        state.filters.date_to = end;
      }
      state.activeSmartAlbumId = null;
      state.page = 1;
      syncFilterUI();
      loadTree();
    });
  });

  if ($("btn-clear-filters")) {
    $("btn-clear-filters").onclick = () => {
      state.filters = { q: "", tags: "", date_from: "", date_to: "", orientation: "" };
      state.activeSmartAlbumId = null;
      state.selectedFolder = null;
      state.page = 1;
      syncFilterUI();
      renderSmartAlbums();
      loadTree();
    };
  }

  if ($("btn-save-smart-album")) {
    $("btn-save-smart-album").onclick = async () => {
      const defaultName = state.filters.q || state.filters.tags || state.filters.orientation || "Mi álbum inteligente";
      const name = window.prompt("Nombre del álbum inteligente:", defaultName);
      if (!name || !name.trim()) return;
      const filters = {};
      if (state.filters.q.trim()) filters.q = state.filters.q.trim();
      if (state.filters.tags.trim()) filters.tags = state.filters.tags.trim();
      if (state.filters.date_from.trim()) filters.date_from = state.filters.date_from.trim();
      if (state.filters.date_to.trim()) filters.date_to = state.filters.date_to.trim();
      if (state.filters.orientation.trim()) filters.orientation = state.filters.orientation.trim();
      if (state.selectedFolder) filters.folder = state.selectedFolder;

      try {
        const created = await api("/api/smart-albums", "POST", {
          name: name.trim(),
          icon: "📁",
          filters,
          job_id: state.jobId,
        });
        state.activeSmartAlbumId = created.id;
        await loadSmartAlbums();
        syncFilterUI();
      } catch (err) {
        showToast(`Error al guardar álbum: ${err.message}`, "warn");
      }
    };
  }

  if ($("btn-open-dest")) {
    $("btn-open-dest").onclick = async () => {
      try {
        await api("/api/system/open-folder", "POST", {
          job_id: state.jobId,
          path: $("dest-dir").value.trim() || null,
        });
        logActivity("Carpeta destino abierta en el explorador.");
      } catch (err) {
        showToast(`No se pudo abrir la carpeta: ${err.message}`, "warn");
      }
    };
  }
}

refreshHealth();
bindEvents();
syncFilterUI();
loadSmartAlbums();
updateExportButtonState();
connectSSE();
