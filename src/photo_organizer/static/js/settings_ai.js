/** Settings modal, Key People, Face Clusters whitelist, and AI optimizer/debate/plan actions. */

import * as api from "./api.js";
import { el, escapeHtml, pushActivity, showToast, state } from "./state.js";

export function applyTheme(theme) {
  const resolved = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = resolved;
  localStorage.setItem("cronofotos_theme", resolved);
  const btn = el("btn-theme");
  if (btn) btn.textContent = resolved === "light" ? "Tema: Claro" : "Tema: Oscuro";
}

export function renderHealthSummary(h) {
  const badges = el("health-badges");
  if (!badges) return;
  const allOk = h.exiftool_available && h.ffmpeg_available && h.ai_ok;
  const aiTip = h.ai_ok ? "agy OK" : "Fallback local";
  badges.innerHTML = allOk
    ? `<span class="badge ok" title="${aiTip}">Sistema listo</span>`
    : `<span class="badge warn" title="${aiTip}">Revisar herramientas</span>`;
  const detail = el("settings-health-detail");
  if (detail) {
    detail.innerHTML = `
      <span class="badge ${h.exiftool_available ? "ok" : "warn"}">ExifTool: ${h.exiftool_available ? "OK" : "Falta"}</span>
      <span class="badge ${h.ffmpeg_available ? "ok" : "warn"}">FFmpeg: ${h.ffmpeg_available ? "OK" : "Falta"}</span>
      <span class="badge ${h.ai_ok ? "ok" : "warn"}">IA (${escapeHtml(h.ai_model || "agy")}): ${h.ai_ok ? "OK" : "Sin CLI"}</span>`;
  }
}

export async function refreshCustomPlaces() {
  const list = el("places-list");
  if (!list) return;
  try {
    const res = await api.fetchCustomPlaces();
    const places = res.places || [];
    list.innerHTML = places.length
      ? places
          .map(
            (p) => `<div class="person-chip">
              <span>${escapeHtml(p.name)} (${Number(p.lat).toFixed(3)}, ${Number(p.lon).toFixed(3)} · ${p.radius_km}km)</span>
              <button type="button" class="icon-btn" data-del-place="${escapeHtml(p.id)}">×</button>
            </div>`
          )
          .join("")
      : '<span class="muted" style="font-size:0.8rem;">Sin lugares personalizados.</span>';
    list.querySelectorAll("button[data-del-place]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api.deleteCustomPlace(btn.dataset.delPlace);
        await refreshCustomPlaces();
      });
    });
  } catch {
    // ignore
  }
}

export async function refreshPeopleAndFaces() {
  try {
    const pRes = await api.fetchPeople();
    const plist = el("people-list");
    if (plist) {
      plist.innerHTML = (pRes.people || [])
        .map(
          (p) => `<div class="person-chip">
            <img src="/api/people/${encodeURIComponent(p.id)}/image" alt="${escapeHtml(p.label)}" />
            <span>${escapeHtml(p.label)}</span>
            <button type="button" class="icon-btn" data-del-person="${escapeHtml(p.id)}">×</button>
          </div>`
        )
        .join("");
      plist.querySelectorAll("button[data-del-person]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api.deletePerson(btn.dataset.delPerson);
          refreshPeopleAndFaces();
        });
      });
    }
    const fRes = await api.fetchFaceClusters();
    const fgrid = el("face-clusters-grid");
    if (fgrid) {
      fgrid.innerHTML = (fRes.clusters || [])
        .map(
          (c) => `<div class="face-cluster-card${c.ignored ? " ignored" : ""}">
            <img src="${escapeHtml(c.url)}" alt="${escapeHtml(c.cluster_id)}" />
            <div class="face-cluster-meta">${c.count} fotos</div>
            <input type="text" value="${escapeHtml(c.label)}" placeholder="Nombre..." data-cid="${escapeHtml(c.cluster_id)}" />
            <div class="face-cluster-btns">
              <button type="button" class="btn small" data-save-face="${escapeHtml(c.cluster_id)}">Guardar</button>
              <button type="button" class="btn small secondary" data-ign-face="${escapeHtml(c.cluster_id)}" data-ign="${c.ignored ? "0" : "1"}">${c.ignored ? "Incluir" : "Ignorar"}</button>
            </div>
          </div>`
        )
        .join("");
      fgrid.querySelectorAll("button[data-save-face]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const cid = btn.dataset.saveFace;
          const lbl = fgrid.querySelector(`input[data-cid="${cid}"]`)?.value || "";
          await api.updateFaceCluster(cid, { label: lbl });
          refreshPeopleAndFaces();
        });
      });
      fgrid.querySelectorAll("button[data-ign-face]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          await api.updateFaceCluster(btn.dataset.ignFace, { ignored: btn.dataset.ign === "1" });
          refreshPeopleAndFaces();
        });
      });
    }
  } catch {
    // non-fatal
  }
}

export function renderAiSuggestions(onApplied) {
  const panel = el("ai-optimizer-panel");
  const list = el("ai-suggestions-list");
  const eng = el("ai-optimizer-engine");
  if (!panel || !list) return;
  if (eng) eng.textContent = state.aiOptimizeEngine || "";
  if (!state.aiSuggestions.length) {
    list.innerHTML = '<p class="muted">No hay sugerencias estructurales pendientes.</p>';
  } else {
    list.innerHTML = state.aiSuggestions
      .map(
        (s, idx) => `<label class="ai-suggestion-row">
          <input type="checkbox" class="ai-sug-check" data-idx="${idx}" checked />
          ${s.thumb_url ? `<img class="ai-sug-thumb" src="${escapeHtml(s.thumb_url)}" alt="" />` : ""}
          <div class="ai-sug-body">
            <strong>${escapeHtml(s.type?.toUpperCase())}</strong>:
            <span>${escapeHtml(Array.isArray(s.before) ? s.before.join(" + ") : s.before)}</span> →
            <span>${escapeHtml(Array.isArray(s.after) ? s.after.join(" | ") : s.after)}</span>
            <div class="muted">${escapeHtml(s.reason || "")}</div>
          </div>
        </label>`
      )
      .join("");
  }
  panel.classList.remove("hidden");
  el("btn-ai-apply-suggestions").onclick = async () => {
    const selected = [];
    list.querySelectorAll(".ai-sug-check:checked").forEach((chk) => {
      const s = state.aiSuggestions[Number(chk.dataset.idx)];
      if (s) selected.push(s);
    });
    if (!selected.length || !state.jobId) return;
    try {
      const res = await api.applyAiSuggestions(state.jobId, selected);
      showToast(`Aplicadas ${res.applied || 0} sugerencias IA.`, "ok");
      panel.classList.add("hidden");
      await onApplied();
    } catch (err) {
      showToast(err.message, "error");
    }
  };
}

export function bindSettingsAndAiEvents(onTreeMutated) {
  el("btn-theme")?.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    applyTheme(next);
  });
  el("btn-settings")?.addEventListener("click", async () => {
    try {
      const cfg = await api.fetchSettings();
      if (el("cfg-exiftool")) el("cfg-exiftool").value = cfg.exiftool_path || "";
      if (el("cfg-ffmpeg")) el("cfg-ffmpeg").value = cfg.ffmpeg_path || "";
      if (el("cfg-antigravity-cli")) el("cfg-antigravity-cli").value = cfg.antigravity_cli || "agy";
      if (el("cfg-antigravity-model")) el("cfg-antigravity-model").value = cfg.model || "gemini-4-hydrogen-medium";
    } catch {
      // ignore
    }
    await refreshPeopleAndFaces();
    await refreshCustomPlaces();
    el("settings-modal")?.showModal();
  });
  el("btn-add-place")?.addEventListener("click", async () => {
    const name = el("place-name")?.value.trim() || "";
    const lat = Number(el("place-lat")?.value);
    const lon = Number(el("place-lon")?.value);
    const radius_km = Number(el("place-radius")?.value || 1.0);
    if (!name || Number.isNaN(lat) || Number.isNaN(lon)) {
      return showToast("Indica nombre, latitud y longitud.", "error");
    }
    try {
      await api.addCustomPlace({ name, lat, lon, radius_km });
      if (el("place-name")) el("place-name").value = "";
      await refreshCustomPlaces();
      showToast(`Lugar "${name}" guardado.`, "ok");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-close-settings")?.addEventListener("click", () => el("settings-modal")?.close());
  el("settings-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      const res = await api.saveSettings({
        exiftool_path: el("cfg-exiftool")?.value || "",
        ffmpeg_path: el("cfg-ffmpeg")?.value || "",
        antigravity_cli: el("cfg-antigravity-cli")?.value || "agy",
        model: el("cfg-antigravity-model")?.value || "gemini-4-hydrogen-medium",
      });
      renderHealthSummary(await api.fetchHealth());
      if (res.warning) showToast(res.warning, "warn");
      else showToast("Configuración guardada.", "ok");
      el("settings-modal")?.close();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-add-person")?.addEventListener("click", async () => {
    const label = el("person-label")?.value.trim();
    const file = el("person-file")?.files?.[0];
    if (!label || !file) return showToast("Indica nombre y foto de referencia.", "error");
    const fd = new FormData();
    fd.append("label", label);
    fd.append("file", file);
    try {
      await api.uploadPerson(fd);
      if (el("person-label")) el("person-label").value = "";
      if (el("person-file")) el("person-file").value = "";
      await refreshPeopleAndFaces();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-discover-faces")?.addEventListener("click", async () => {
    try {
      await api.discoverFaces(state.jobId);
      if (el("faces-discover-status")) el("faces-discover-status").textContent = "Analizando rostros...";
      setTimeout(refreshPeopleAndFaces, 1500);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-ai-close-panel")?.addEventListener("click", () => el("ai-optimizer-panel")?.classList.add("hidden"));
  el("btn-ai-optimize")?.addEventListener("click", async () => {
    if (!state.jobId) return showToast("Primero organiza una carpeta.", "error");
    try {
      const res = await api.fetchAiSuggestions(state.jobId);
      state.aiSuggestions = res.suggestions || [];
      state.aiOptimizeEngine = res.engine || "";
      renderAiSuggestions(onTreeMutated);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-ai-regenerate")?.addEventListener("click", async () => {
    if (!state.jobId) return showToast("Primero organiza una carpeta.", "error");
    showToast("Regenerando nombres con IA...", "info");
    try {
      const res = await api.regenerateAiNames(state.jobId);
      showToast(`Nombres regenerados (${res.renamed || 0} carpetas).`, "ok");
      await onTreeMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-ai-enrich")?.addEventListener("click", async () => {
    if (!state.jobId) return showToast("Primero organiza una carpeta.", "error");
    showToast("Enriqueciendo catálogo con IA...", "info");
    try {
      const res = await api.enrichAiCatalog(state.jobId, true);
      showToast(`Catálogo enriquecido (${res.enriched_folders || 0} carpetas).`, "ok");
      await onTreeMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  el("btn-ai-debate")?.addEventListener("click", () => runDebateFlow(false, onTreeMutated));
  el("btn-ai-debate-resume")?.addEventListener("click", () => runDebateFlow(true, onTreeMutated));
  el("btn-ai-cancel-run")?.addEventListener("click", () => api.cancelAi().catch(() => {}));
}

async function runDebateFlow(resume, onTreeMutated) {
  if (!state.jobId) return showToast("Primero organiza una carpeta.", "error");
  const prog = el("ai-debate-progress");
  if (prog) {
    prog.textContent = "Debate IA en curso...";
    prog.classList.remove("hidden");
  }
  try {
    const res = await api.runAiDebate({ job_id: state.jobId, resume });
    const label = res.progress_label || `${res.completed_folders || 0}/${res.total_folders || 0} carpetas listas`;
    if (prog) prog.textContent = label;
    if (el("btn-ai-debate-resume")) el("btn-ai-debate-resume").disabled = !res.can_resume;
    if (res.paused) showToast(res.pause_reason || "Debate pausado.", "warn");
    else showToast("Debate IA completado.", "ok");
    pushActivity(`Debate IA: ${res.progress_label || res.status}`);
    await onTreeMutated();
  } catch (err) {
    showToast(err.message, "error");
  }
}
