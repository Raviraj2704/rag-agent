// API client: auth + token refresh, workspace scoping, REST helpers, upload progress, and SSE streaming.

export const APP_NAME = "Research Agent";
export const API_BASE = String(import.meta.env?.VITE_API_URL || "http://localhost:8000").replace(/\/+$/, "");

const STORAGE_KEY = "rag-agent.session";
const WORKSPACE_KEY = "rag-agent.workspace";
const NETWORK_MESSAGE = "Can't reach the server. Check your connection and try again.";

export class ApiError extends Error {
  constructor(status, message, retryAfter = 0) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

// ---------- session & active workspace ----------
function loadSession() {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
    return raw && raw.access && raw.refresh && raw.user ? raw : null;
  } catch {
    return null;
  }
}

let session = loadSession();
let activeWorkspaceId = (() => {
  try {
    return localStorage.getItem(WORKSPACE_KEY) || "";
  } catch {
    return "";
  }
})();

const listeners = new Set();

function saveSession(next) {
  session = next;
  try {
    if (next) localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    else {
      localStorage.removeItem(STORAGE_KEY);
      localStorage.removeItem(WORKSPACE_KEY);
      activeWorkspaceId = "";
    }
  } catch {
    /* storage blocked */
  }
  listeners.forEach((fn) => fn(session));
}

export const getSession = () => session;

export function onSession(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function getActiveWorkspaceId() {
  return activeWorkspaceId;
}

export function setActiveWorkspaceId(id) {
  activeWorkspaceId = id || "";
  try {
    if (activeWorkspaceId) localStorage.setItem(WORKSPACE_KEY, activeWorkspaceId);
    else localStorage.removeItem(WORKSPACE_KEY);
  } catch {
    /* storage blocked */
  }
}

function workspaceHeaders() {
  return activeWorkspaceId ? { "X-Workspace-Id": activeWorkspaceId } : {};
}

function storeTokens(data) {
  saveSession({ access: data.access_token, refresh: data.refresh_token, user: data.user });
}

// ---------- errors ----------
export function errorMessage(detail) {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] || {};
    const field = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : "";
    const msg = String(first.msg || "Invalid input").replace(/^Value error, /, "");
    return field && field !== "body" ? `${field}: ${msg}` : msg;
  }
  return "";
}

async function toError(res) {
  let detail = "";
  try {
    detail = errorMessage((await res.json())?.detail);
  } catch {
    /* body was not JSON */
  }
  const retryAfter = Number(res.headers.get("Retry-After")) || 0;
  if (!detail) {
    detail = res.status >= 500 ? "Something went wrong on our side. Please try again." : "Request failed.";
  }
  return new ApiError(res.status, detail, retryAfter);
}

// ---------- token refresh (single flight) ----------
let refreshing = null;

function refreshTokens() {
  if (!session?.refresh) return Promise.resolve(false);
  if (!refreshing) {
    refreshing = (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/v1/auth/refresh`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: session.refresh }),
        });
        if (!res.ok) {
          if (res.status === 401) saveSession(null);
          return false;
        }
        storeTokens(await res.json());
        return true;
      } catch {
        return false;
      } finally {
        refreshing = null;
      }
    })();
  }
  return refreshing;
}

// ---------- generic JSON request ----------
async function request(path, { method = "GET", body, auth = true, signal, includeWorkspace = true } = {}) {
  const send = () =>
    fetch(`${API_BASE}${path}`, {
      method,
      signal,
      headers: {
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
        ...(auth && session ? { Authorization: `Bearer ${session.access}` } : {}),
        ...(auth && includeWorkspace ? workspaceHeaders() : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });

  let res;
  try {
    res = await send();
    if (res.status === 401 && auth && session && (await refreshTokens())) res = await send();
  } catch (err) {
    if (err?.name === "AbortError") throw err;
    throw new ApiError(0, NETWORK_MESSAGE);
  }
  if (!res.ok) throw await toError(res);
  return res.status === 204 ? null : res.json();
}

// ---------- auth ----------
export async function register(email, password, name = "") {
  const data = await request("/api/v1/auth/register", {
    method: "POST",
    body: { email, password, name },
    auth: false,
  });
  storeTokens(data);
  if (window.location.pathname !== "/") window.history.replaceState({}, "", "/");
  return data.user;
}

export async function login(email, password) {
  const data = await request("/api/v1/auth/login", {
    method: "POST",
    body: { email, password },
    auth: false,
  });
  storeTokens(data);
  if (window.location.pathname !== "/") window.history.replaceState({}, "", "/");
  return data.user;
}

export function logout() {
  saveSession(null);
}

export async function logoutEverywhere() {
  await request("/api/v1/auth/logout-all", { method: "POST", includeWorkspace: false });
  saveSession(null);
}

export async function deleteAccount(password) {
  await request("/api/v1/auth/delete-account", { method: "POST", body: { password }, includeWorkspace: false });
  saveSession(null);
}

// ---------- workspaces & RBAC ----------
export const listWorkspaces = () => request("/api/v1/workspaces", { includeWorkspace: false });
export const createWorkspace = (name) =>
  request("/api/v1/workspaces", { method: "POST", body: { name }, includeWorkspace: false });
export const listWorkspaceMembers = (workspaceId) =>
  request(`/api/v1/workspaces/${encodeURIComponent(workspaceId)}/members`, { includeWorkspace: false });
export const addWorkspaceMember = (workspaceId, email, role) =>
  request(`/api/v1/workspaces/${encodeURIComponent(workspaceId)}/members`, {
    method: "POST",
    body: { email, role },
    includeWorkspace: false,
  });
export const updateWorkspaceMemberRole = (workspaceId, userId, role) =>
  request(`/api/v1/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`, {
    method: "PATCH",
    body: { role },
    includeWorkspace: false,
  });
export const removeWorkspaceMember = (workspaceId, userId) =>
  request(`/api/v1/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`, {
    method: "DELETE",
    includeWorkspace: false,
  });

// ---------- documents ----------
export const listDocuments = () => request("/api/v1/documents");
export const getDocument = (id) => request(`/api/v1/documents/${encodeURIComponent(id)}`);
export const deleteDocument = (id) => request(`/api/v1/documents/${encodeURIComponent(id)}`, { method: "DELETE" });

export async function fetchDocumentBlob(id) {
  const send = () =>
    fetch(`${API_BASE}/api/v1/documents/${encodeURIComponent(id)}/file`, {
      headers: {
        ...(session ? { Authorization: `Bearer ${session.access}` } : {}),
        ...workspaceHeaders(),
      },
    });

  let res = await send();
  if (res.status === 401 && session && (await refreshTokens())) res = await send();
  if (!res.ok) throw await toError(res);
  const blob = await res.blob();
  return {
    blob,
    url: URL.createObjectURL(blob),
    contentType: res.headers.get("Content-Type") || blob.type || "application/octet-stream",
  };
}

export function uploadDocument(file, onProgress) {
  const attempt = () =>
    new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/api/v1/documents`);
      if (session) xhr.setRequestHeader("Authorization", `Bearer ${session.access}`);
      if (activeWorkspaceId) xhr.setRequestHeader("X-Workspace-Id", activeWorkspaceId);
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && onProgress) onProgress(Math.round((e.loaded / e.total) * 100));
      };
      xhr.onload = () => {
        let data = null;
        try {
          data = JSON.parse(xhr.responseText);
        } catch {
          /* not JSON */
        }
        if (xhr.status >= 200 && xhr.status < 300) return resolve(data);
        const fallback = xhr.status >= 500 ? "Something went wrong on our side. Please try again." : "Upload failed.";
        reject(
          new ApiError(
            xhr.status,
            errorMessage(data?.detail) || fallback,
            Number(xhr.getResponseHeader("Retry-After")) || 0
          )
        );
      };
      xhr.onerror = () => reject(new ApiError(0, NETWORK_MESSAGE));
      xhr.ontimeout = () => reject(new ApiError(0, "The upload took too long. Please try again."));
      xhr.timeout = 5 * 60 * 1000;
      const form = new FormData();
      form.append("file", file);
      xhr.send(form);
    });

  return attempt().catch(async (err) => {
    if (err.status === 401 && (await refreshTokens())) return attempt();
    throw err;
  });
}

// ---------- conversations ----------
export const listConversations = () => request("/api/v1/conversations?limit=100");
export const getConversation = (id) => request(`/api/v1/conversations/${encodeURIComponent(id)}`);
export const createConversation = () => request("/api/v1/conversations", { method: "POST", body: {} });
export const deleteConversation = (id) => request(`/api/v1/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });

// ---------- SSE streaming ----------
export function parseSSEBlock(block) {
  let event = "message";
  const dataLines = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
  }
  if (!dataLines.length) return null;
  try {
    return { event, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return null;
  }
}

export async function streamMessage(conversationId, { message, documentIds, signal, onEvent }) {
  const open = () =>
    fetch(`${API_BASE}/api/v1/conversations/${encodeURIComponent(conversationId)}/messages`, {
      method: "POST",
      signal,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${session?.access ?? ""}`,
        ...workspaceHeaders(),
      },
      body: JSON.stringify({ message, document_ids: documentIds?.length ? documentIds : null }),
    });

  let res;
  try {
    res = await open();
    if (res.status === 401 && (await refreshTokens())) res = await open();
  } catch (err) {
    if (err?.name === "AbortError") throw err;
    throw new ApiError(0, NETWORK_MESSAGE);
  }
  if (!res.ok) throw await toError(res);
  if (!res.body) throw new ApiError(0, "Streaming is not supported in this browser.");

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      let end;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        const parsed = parseSSEBlock(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        if (parsed) onEvent(parsed.event, parsed.data);
      }
    }
  } catch (err) {
    if (err?.name === "AbortError") throw err;
    throw new ApiError(0, "The connection was interrupted. Please try again.");
  }
}