/** Clean fetch wrappers for all CronoFotos /api/* endpoints. */

async function requestJson(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    throw new Error(data.detail || data.message || `Error HTTP ${res.status}`);
  }
  return data;
}

const postJson = (url, body = {}) =>
  requestJson(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

const putJson = (url, body = {}) =>
  requestJson(url, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

const patchJson = (url, body = {}) =>
  requestJson(url, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const fetchHealth = () => requestJson("/api/health");
export const fetchSettings = () => requestJson("/api/settings");
export const saveSettings = (payload) => postJson("/api/settings", payload);
export const browseFolder = (initialDir = null) => postJson("/api/system/browse-folder", { initial_dir: initialDir });

export const startScan = (payload) => postJson("/api/scan/start", payload);
export const pauseScan = () => postJson("/api/scan/pause");
export const resumeScan = () => postJson("/api/scan/resume");
export const fetchScanStatus = () => requestJson("/api/scan/status");

export function fetchTree(params) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== null && v !== undefined && String(v).trim() !== "") qs.set(k, String(v));
  });
  return requestJson(`/api/tree?${qs.toString()}`);
}

export const reclusterTree = (payload) => postJson("/api/tree/recluster", payload);
export const renameFolder = (jobId, oldFolder, newFolder) =>
  postJson("/api/tree/folders/rename", { job_id: jobId, old_folder: oldFolder, new_folder: newFolder });
export const mergeFolders = (jobId, fromFolder, toFolder) =>
  postJson("/api/tree/folders/merge", { job_id: jobId, from_folder: fromFolder, to_folder: toFolder });
export const splitFolder = (jobId, folder, mode = "day") =>
  postJson("/api/tree/split", { job_id: jobId, folder, mode });
export const createFolder = (jobId, folder) =>
  postJson("/api/tree/folders/create", { job_id: jobId, folder });

export const fetchSmartAlbums = (jobId) =>
  requestJson(jobId ? `/api/smart-albums?job_id=${encodeURIComponent(jobId)}` : "/api/smart-albums");
export const createSmartAlbum = (payload) => postJson("/api/smart-albums", payload);
export const updateSmartAlbum = (id, payload) => putJson(`/api/smart-albums/${encodeURIComponent(id)}`, payload);
export const deleteSmartAlbum = (id) =>
  requestJson(`/api/smart-albums/${encodeURIComponent(id)}`, { method: "DELETE" });

export const exportTree = (payload) => postJson("/api/export", payload);
export const openDestFolder = (jobId, path = null) =>
  postJson("/api/system/open-folder", { job_id: jobId, path });
export const exportPlan = (jobId) => postJson("/api/tree/plan/export", { job_id: jobId });
export const importPlan = (payload) => postJson("/api/tree/plan/import", payload);
export const refineTree = (payload) => postJson("/api/tree/refine", payload);

export const runAiDebate = (payload) => postJson("/api/tree/ai-debate", payload);
export const fetchAiSuggestions = (jobId) => postJson("/api/tree/ai-suggestions", { job_id: jobId });
export const applyAiSuggestions = (jobId, suggestions) =>
  postJson("/api/tree/apply-suggestions", { job_id: jobId, suggestions });
export const regenerateAiNames = (jobId) => postJson("/api/ai/regenerate", { job_id: jobId });
export const enrichAiCatalog = (jobId, preserveManual = true) =>
  postJson("/api/ai/enrich-catalog", { job_id: jobId, preserve_manual: preserveManual });
export const cancelAi = () => postJson("/api/ai/cancel");

export const fetchPeople = () => requestJson("/api/people");
export const uploadPerson = (formData) => requestJson("/api/people", { method: "POST", body: formData });
export const deletePerson = (id) => requestJson(`/api/people/${encodeURIComponent(id)}`, { method: "DELETE" });

export const discoverFaces = (jobId) => postJson("/api/faces/discover", { job_id: jobId });
export const fetchFaceStatus = () => requestJson("/api/faces/discover/status");
export const fetchFaceClusters = () => requestJson("/api/faces/clusters");
export const updateFaceCluster = (cid, body) => patchJson(`/api/faces/clusters/${encodeURIComponent(cid)}`, body);

export const fetchCustomPlaces = () => requestJson("/api/settings/places");
export const addCustomPlace = (payload) => postJson("/api/settings/places", payload);
export function fetchCurateQueue(params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== null && v !== undefined && String(v).trim() !== "") qs.set(k, String(v));
  });
  return requestJson(`/api/curate/queue?${qs.toString()}`);
}
export const applySwipeCuration = (payload) => postJson("/api/curate/apply", payload);
export const recordCurateDecision = (payload) => postJson("/api/curate/decision", payload);
export const undoCurateDecision = (payload = {}) => postJson("/api/curate/undo", payload);
export const fetchQuarantine = (jobId = null) =>
  requestJson(jobId ? `/api/curate/quarantine?job_id=${encodeURIComponent(jobId)}` : "/api/curate/quarantine");
export const restoreQuarantine = (payload) => postJson("/api/curate/quarantine/restore", payload);
export const emptyQuarantine = (jobId = null) =>
  requestJson(jobId ? `/api/curate/quarantine?job_id=${encodeURIComponent(jobId)}` : "/api/curate/quarantine", {
    method: "DELETE",
  });
export const deleteCustomPlace = (id) =>
  requestJson(`/api/settings/places/${encodeURIComponent(id)}`, { method: "DELETE" });

export const batchClassifyMedia = (jobId, items) => postJson("/api/media/batch-classify", { job_id: jobId, items });
export const fetchExportSummary = (jobId) =>
  requestJson(jobId ? `/api/export/summary?job_id=${encodeURIComponent(jobId)}` : "/api/export/summary");

export const cleanGenericNames = (jobId) => postJson("/api/tree/clean-generic-names", { job_id: jobId });
export const fetchTreeSnapshots = (jobId) =>
  requestJson(jobId ? `/api/tree/snapshots?job_id=${encodeURIComponent(jobId)}` : "/api/tree/snapshots");
export const createTreeSnapshot = (jobId, name) => postJson("/api/tree/snapshots", { job_id: jobId, name });
export const restoreTreeSnapshot = (snapshotId) =>
  postJson(`/api/tree/snapshots/${encodeURIComponent(snapshotId)}/restore`, {});
