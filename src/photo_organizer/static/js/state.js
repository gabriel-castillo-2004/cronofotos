/** Centralized frontend state and DOM/UI helpers for CronoFotos. */

export const state = {
  stage: "setup", // "setup" | "scanning" | "curate"
  jobId: null,
  folders: [],
  allFolders: [],
  selectedFolder: null,
  collapsedGroups: new Set(),
  page: 1,
  pageSize: 50,
  total: 0,
  lastItems: [],
  searchQuery: "",
  tagsQuery: "",
  dateFrom: "",
  dateTo: "",
  orientationFilter: "",
  activeSmartAlbumId: null,
  smartAlbums: [],
  lastSnap: null,
  lastPhase: null,
  activityItems: [],
  aiSuggestions: [],
  aiOptimizeEngine: "",
  settings: {},
};

export const el = (id) => document.getElementById(id);

export function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

let toastTimer = null;

export function showToast(msg, kind = "info") {
  const toast = el("result-toast");
  if (!toast) return;
  toast.textContent = msg;
  toast.className = `toast-banner toast-${kind}`;
  toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), 5000);
}

export function pushActivity(msg) {
  const latest = el("activity-latest");
  const list = el("activity-log");
  const stamp = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const text = `${stamp} · ${msg}`;
  if (latest) latest.textContent = text;
  state.activityItems.unshift(text);
  if (state.activityItems.length > 30) state.activityItems.pop();
  if (list) {
    list.innerHTML = state.activityItems.map((it) => `<li>${escapeHtml(it)}</li>`).join("");
  }
}

export const logActivity = pushActivity;
