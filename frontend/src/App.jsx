import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Building2,
  Check,
  ChevronDown,
  FileText,
  LoaderCircle,
  LogOut,
  Menu,
  MessageSquare,
  Moon,
  Plus,
  ShieldAlert,
  Sparkles,
  Sun,
  Trash2,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import * as api from "./api.js";
import Auth from "./Auth.jsx";
import Chat from "./Chat.jsx";
import Documents from "./Documents.jsx";

function useSession() {
  const [session, setSession] = useState(api.getSession());
  useEffect(() => api.onSession(setSession), []);
  return session;
}

function useTheme() {
  const [theme, setTheme] = useState(() => {
    try {
      const saved = localStorage.getItem("rag-agent.theme");
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      /* ignore */
    }
    return "dark";
  });

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    try {
      localStorage.setItem("rag-agent.theme", theme);
    } catch {
      /* ignore */
    }
  }, [theme]);

  const toggle = () => setTheme((t) => (t === "dark" ? "light" : "dark"));
  return { theme, toggle };
}

function useDocuments(workspaceId) {
  const [docs, setDocs] = useState(null);
  const [error, setError] = useState("");

  const reload = useCallback(async () => {
    if (!workspaceId) return;
    try {
      setDocs(await api.listDocuments());
      setError("");
    } catch (err) {
      setError(err.message);
      setDocs((d) => d ?? []);
    }
  }, [workspaceId]);

  useEffect(() => {
    setDocs(null);
    reload();
  }, [reload]);

  const processing = Boolean(docs?.some((d) => d.status === "processing"));
  useEffect(() => {
    if (!processing) return undefined;
    const timer = setInterval(reload, 2500);
    return () => clearInterval(timer);
  }, [processing, reload]);

  return { docs, error, reload };
}

function timeAgo(iso) {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return "now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`;
  if (seconds < 604800) return `${Math.floor(seconds / 86400)}d`;
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

// ---------- Team & RBAC Modal ----------
function TeamModal({ workspace, currentUserId, onClose }) {
  const [members, setMembers] = useState(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("member");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const canManage = workspace.role === "owner" || workspace.role === "admin";

  const load = useCallback(async () => {
    try {
      setMembers(await api.listWorkspaceMembers(workspace.id));
      setError("");
    } catch (err) {
      setError(err.message);
      setMembers([]);
    }
  }, [workspace.id]);

  useEffect(() => {
    load();
  }, [load]);

  async function invite(e) {
    e.preventDefault();
    if (!email.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.addWorkspaceMember(workspace.id, email.trim(), role);
      setEmail("");
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function changeRole(userId, nextRole) {
    setError("");
    try {
      await api.updateWorkspaceMemberRole(workspace.id, userId, nextRole);
      await load();
    } catch (err) {
      setError(err.message);
    }
  }

  async function removeMember(userId) {
    setError("");
    try {
      await api.removeWorkspaceMember(workspace.id, userId);
      await load();
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <div className="fixed inset-0 z-50 grid place-items-end md:place-items-center" role="dialog" aria-modal="true" aria-label="Workspace members">
      <button type="button" aria-label="Close" className="fade absolute inset-0 bg-black/50 backdrop-blur-[2px]" onClick={onClose} />
      <div className="sheet relative w-full max-w-lg rounded-t-3xl border border-line bg-surface p-5 shadow-2xl md:rounded-2xl">
        <div className="mb-4 flex items-center justify-between">
          <div className="min-w-0">
            <h2 className="truncate font-display text-lg font-semibold">{workspace.name}</h2>
            <p className="text-xs text-muted">Team access &amp; role permissions ({workspace.role})</p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="grid size-9 place-items-center rounded-lg text-muted hover:bg-surface-2 hover:text-ink">
            <X className="size-4" />
          </button>
        </div>

        {canManage && (
          <form onSubmit={invite} className="mb-4 flex flex-col gap-2 sm:flex-row">
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="teammate@company.com"
              required
              className="h-10 min-w-0 flex-1 rounded-xl border border-line bg-bg px-3 text-sm outline-none focus:border-primary"
            />
            <select
              value={role}
              onChange={(e) => setRole(e.target.value)}
              aria-label="Member role"
              className="h-10 rounded-xl border border-line bg-bg px-2.5 text-sm outline-none focus:border-primary"
            >
              <option value="viewer">Viewer</option>
              <option value="member">Member</option>
              <option value="admin">Admin</option>
            </select>
            <button
              type="submit"
              disabled={busy || !email.trim()}
              className="flex h-10 items-center justify-center gap-1.5 rounded-xl bg-primary px-4 text-sm font-medium text-white hover:bg-strong disabled:opacity-50"
            >
              {busy ? <LoaderCircle className="size-4 animate-spin" /> : <UserPlus className="size-4" />}
              Add
            </button>
          </form>
        )}

        {error && <p role="alert" className="mb-3 rounded-xl bg-danger-soft px-3 py-2 text-xs text-danger">{error}</p>}

        <div className="thin-scroll max-h-72 space-y-2 overflow-y-auto pr-1">
          {members === null ? (
            <div className="space-y-2">
              <div className="skeleton h-12" />
              <div className="skeleton h-12" />
            </div>
          ) : (
            members.map((m) => (
              <div key={m.user_id} className="flex items-center justify-between gap-3 rounded-xl border border-line bg-bg/60 px-3 py-2.5">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium">
                    {m.name || m.email} {m.user_id === currentUserId && <span className="text-xs text-muted">(you)</span>}
                  </p>
                  <p className="truncate text-xs text-muted">{m.email}</p>
                </div>
                {canManage && m.role !== "owner" && m.user_id !== currentUserId ? (
                  <div className="flex items-center gap-1.5">
                    <select
                      value={m.role}
                      onChange={(e) => changeRole(m.user_id, e.target.value)}
                      aria-label={`Role for ${m.email}`}
                      className="h-8 rounded-lg border border-line bg-surface px-2 text-xs outline-none focus:border-primary"
                    >
                      <option value="viewer">Viewer</option>
                      <option value="member">Member</option>
                      <option value="admin">Admin</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => removeMember(m.user_id)}
                      aria-label={`Remove ${m.email}`}
                      className="grid size-8 place-items-center rounded-lg text-muted hover:bg-danger-soft hover:text-danger"
                    >
                      <Trash2 className="size-3.5" />
                    </button>
                  </div>
                ) : (
                  <span className="rounded-md bg-soft px-2 py-0.5 text-xs font-medium capitalize text-strong">
                    {m.role}
                  </span>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

// ---------- Account Modal ----------
function AccountModal({ user, onClose }) {
  const [step, setStep] = useState("menu");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run(action) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 grid place-items-end md:place-items-center" role="dialog" aria-modal="true" aria-label="Account">
      <button type="button" aria-label="Close" className="fade absolute inset-0 bg-black/50 backdrop-blur-[2px]" onClick={onClose} />
      <div className="sheet relative w-full max-w-md rounded-t-3xl border border-line bg-surface p-5 shadow-2xl md:rounded-2xl">
        <div className="mb-4 flex items-center justify-between">
          <div className="min-w-0">
            <p className="truncate font-display text-lg font-semibold">{user.name || "Your account"}</p>
            <p className="truncate text-xs text-muted">{user.email}</p>
          </div>
          <button type="button" onClick={onClose} aria-label="Close" className="grid size-9 place-items-center rounded-lg text-muted hover:bg-surface-2">
            <X className="size-4" />
          </button>
        </div>

        {step === "menu" ? (
          <div className="space-y-2">
            <button
              type="button"
              onClick={() => api.logout()}
              className="flex h-12 w-full items-center gap-3 rounded-xl border border-line px-3.5 text-left text-sm font-medium hover:bg-surface-2"
            >
              <LogOut className="size-4 text-muted" /> Sign out
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => run(() => api.logoutEverywhere())}
              className="flex h-12 w-full items-center gap-3 rounded-xl border border-line px-3.5 text-left text-sm font-medium hover:bg-surface-2 disabled:opacity-60"
            >
              {busy ? <LoaderCircle className="size-4 animate-spin" /> : <ShieldAlert className="size-4 text-muted" />}
              Sign out on all devices
            </button>
            <button
              type="button"
              onClick={() => setStep("delete")}
              className="flex h-12 w-full items-center gap-3 rounded-xl border border-danger/30 px-3.5 text-left text-sm font-medium text-danger hover:bg-danger-soft"
            >
              <Trash2 className="size-4" /> Delete account…
            </button>
            {error && <p role="alert" className="rounded-xl bg-danger-soft px-3.5 py-2.5 text-xs text-danger">{error}</p>}
          </div>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              run(() => api.deleteAccount(password));
            }}
            className="space-y-3"
          >
            <p className="rounded-xl bg-danger-soft px-3.5 py-2.5 text-xs text-danger">
              This permanently deletes your account, uploaded documents, and conversations. It cannot be undone.
            </p>
            <label htmlFor="delete-password" className="block text-xs font-medium text-muted">
              Enter your password to confirm
            </label>
            <input
              id="delete-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="h-11 w-full rounded-xl border border-line bg-bg px-3.5 text-sm outline-none focus:border-danger"
            />
            {error && <p role="alert" className="text-xs text-danger">{error}</p>}
            <div className="flex gap-2">
              <button type="button" onClick={() => { setStep("menu"); setError(""); }} className="h-10 flex-1 rounded-xl border border-line text-sm font-medium hover:bg-surface-2">
                Back
              </button>
              <button
                type="submit"
                disabled={busy || !password}
                className="flex h-10 flex-1 items-center justify-center gap-2 rounded-xl bg-danger text-sm font-semibold text-white disabled:opacity-50"
              >
                {busy && <LoaderCircle className="size-4 animate-spin" />} Delete forever
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}

// ---------- Signed-in Workspace Shell ----------
function WorkspaceShell({ session, theme, onToggleTheme }) {
  const { user } = session;
  const [workspaces, setWorkspaces] = useState(user.workspaces || []);
  const [activeWsId, setActiveWsId] = useState(() => {
    const saved = api.getActiveWorkspaceId();
    const list = user.workspaces || [];
    if (saved && list.some((w) => w.id === saved)) return saved;
    const first = list[0]?.id || "";
    if (first) api.setActiveWorkspaceId(first);
    return first;
  });

  const [wsMenuOpen, setWsMenuOpen] = useState(false);
  const [creatingWs, setCreatingWs] = useState(false);
  const [newWsName, setNewWsName] = useState("");
  const [teamOpen, setTeamOpen] = useState(false);

  const [view, setView] = useState("chat"); // chat | docs
  const [drawer, setDrawer] = useState(false);
  const [account, setAccount] = useState(false);
  const [conversations, setConversations] = useState(null);
  const [convError, setConvError] = useState("");
  const [activeId, setActiveId] = useState(null);
  const [chatKey, setChatKey] = useState(0);
  const [confirmId, setConfirmId] = useState(null);

  const wsMenuRef = useRef(null);

  useEffect(() => {
    api.listWorkspaces().then((list) => {
      setWorkspaces(list);
      setActiveWsId((curr) => {
        if (curr && list.some((w) => w.id === curr)) return curr;
        const next = list[0]?.id || "";
        api.setActiveWorkspaceId(next);
        return next;
      });
    }).catch(() => {});
  }, []);

  useEffect(() => {
    const onDocClick = (e) => {
      if (wsMenuRef.current && !wsMenuRef.current.contains(e.target)) {
        setWsMenuOpen(false);
        setCreatingWs(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  const activeWorkspace = useMemo(
    () => workspaces.find((w) => w.id === activeWsId) || workspaces[0] || null,
    [workspaces, activeWsId]
  );

  const { docs, error: docsError, reload: reloadDocs } = useDocuments(activeWsId);

  const loadConversations = useCallback(async () => {
    if (!activeWsId) return;
    try {
      setConversations(await api.listConversations());
      setConvError("");
    } catch (err) {
      setConvError(err.message);
      setConversations((c) => c ?? []);
    }
  }, [activeWsId]);

  useEffect(() => {
    setConversations(null);
    loadConversations();
  }, [loadConversations]);

  function selectWorkspace(id) {
    if (id === activeWsId) {
      setWsMenuOpen(false);
      return;
    }
    api.setActiveWorkspaceId(id);
    setActiveWsId(id);
    setActiveId(null);
    setChatKey((k) => k + 1);
    setWsMenuOpen(false);
    setCreatingWs(false);
  }

  async function handleCreateWorkspace(e) {
    e.preventDefault();
    if (!newWsName.trim()) return;
    try {
      const ws = await api.createWorkspace(newWsName.trim());
      setWorkspaces((prev) => [...prev, ws]);
      setNewWsName("");
      setCreatingWs(false);
      selectWorkspace(ws.id);
    } catch (err) {
      setConvError(err.message);
    }
  }

  const readyDocs = (docs || []).filter((d) => d.status === "ready");
  const processingCount = (docs || []).filter((d) => d.status === "processing").length;
  const activeTitle = conversations?.find((c) => c.id === activeId)?.title;

  function openChat(id) {
    setActiveId(id);
    setChatKey((k) => k + 1);
    setView("chat");
    setDrawer(false);
  }

  async function removeConversation(id) {
    try {
      await api.deleteConversation(id);
      setConfirmId(null);
      if (id === activeId) openChat(null);
      await loadConversations();
    } catch (err) {
      setConvError(err.message);
    }
  }

  const handleCreated = (conv) => {
    setActiveId(conv.id);
    setConversations((list) => [conv, ...(list || [])]);
  };
  const handleTitle = (id, title) =>
    setConversations((list) => (list || []).map((c) => (c.id === id ? { ...c, title } : c)));

  return (
    <div className="flex h-dvh overflow-hidden bg-bg">
      {drawer && <div className="fade fixed inset-0 z-30 bg-black/50 md:hidden" onClick={() => setDrawer(false)} aria-hidden="true" />}

      <aside
        className={`fixed inset-y-0 left-0 z-40 flex w-[84%] max-w-[300px] flex-col border-r border-line bg-surface transition-transform duration-200 md:static md:w-72 md:max-w-none md:translate-x-0 ${
          drawer ? "translate-x-0" : "-translate-x-full"
        }`}
        aria-label="Sidebar"
      >
        {/* Workspace Switcher */}
        <div className="relative border-b border-line p-3" ref={wsMenuRef}>
          <button
            type="button"
            onClick={() => setWsMenuOpen((o) => !o)}
            className="flex w-full items-center gap-2.5 rounded-xl px-2 py-2 text-left transition hover:bg-surface-2"
          >
            <div className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary text-white">
              <Sparkles className="size-4" />
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate font-display text-sm font-semibold leading-tight">
                {activeWorkspace?.name || api.APP_NAME}
              </p>
              <p className="truncate text-[11px] capitalize text-muted">
                {activeWorkspace?.role || "workspace"}
              </p>
            </div>
            <ChevronDown className={`size-4 shrink-0 text-muted transition ${wsMenuOpen ? "rotate-180" : ""}`} />
          </button>

          {wsMenuOpen && (
            <div className="fade absolute left-3 right-3 top-[60px] z-50 rounded-xl border border-line bg-surface p-1.5 shadow-xl">
              <p className="px-2 py-1 text-[11px] font-medium uppercase tracking-wider text-muted">Workspaces</p>
              <div className="max-h-48 space-y-0.5 overflow-y-auto thin-scroll">
                {workspaces.map((w) => (
                  <button
                    key={w.id}
                    type="button"
                    onClick={() => selectWorkspace(w.id)}
                    className={`flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left text-sm transition ${
                      w.id === activeWsId ? "bg-soft font-medium text-strong" : "hover:bg-surface-2"
                    }`}
                  >
                    <Building2 className="size-4 shrink-0 opacity-75" />
                    <span className="min-w-0 flex-1 truncate">{w.name}</span>
                    {w.id === activeWsId && <Check className="size-3.5 shrink-0" />}
                  </button>
                ))}
              </div>
              <div className="mt-1.5 border-t border-line pt-1.5">
                {creatingWs ? (
                  <form onSubmit={handleCreateWorkspace} className="flex gap-1.5 p-1">
                    <input
                      autoFocus
                      value={newWsName}
                      onChange={(e) => setNewWsName(e.target.value)}
                      placeholder="Workspace name"
                      className="h-8 min-w-0 flex-1 rounded-lg border border-line bg-bg px-2 text-xs outline-none focus:border-primary"
                    />
                    <button type="submit" className="h-8 rounded-lg bg-primary px-2.5 text-xs font-medium text-white hover:bg-strong">
                      Create
                    </button>
                  </form>
                ) : (
                  <button
                    type="button"
                    onClick={() => setCreatingWs(true)}
                    className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-xs font-medium text-muted hover:bg-surface-2 hover:text-ink"
                  >
                    <Plus className="size-3.5" /> New workspace
                  </button>
                )}
              </div>
            </div>
          )}
        </div>

        {/* Primary Actions */}
        <div className="space-y-1.5 p-3">
          <button
            type="button"
            onClick={() => openChat(null)}
            className="flex h-10 w-full items-center justify-center gap-2 rounded-xl bg-primary text-sm font-semibold text-white shadow-sm shadow-primary/25 transition hover:bg-strong active:scale-[0.99]"
          >
            <Plus className="size-4" /> New research
          </button>

          <button
            type="button"
            onClick={() => {
              setView("docs");
              setDrawer(false);
            }}
            aria-current={view === "docs" ? "page" : undefined}
            className={`flex h-10 w-full items-center gap-2.5 rounded-xl px-3 text-sm font-medium transition ${
              view === "docs" ? "bg-soft text-strong" : "text-ink hover:bg-surface-2"
            }`}
          >
            <FileText className="size-4" />
            <span className="flex-1 text-left">Knowledge Base</span>
            {processingCount > 0 ? (
              <LoaderCircle className="size-3.5 animate-spin text-warn" aria-label="Processing" />
            ) : (
              docs && <span className="rounded-md bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted">{docs.length}</span>
            )}
          </button>

          {activeWorkspace && (
            <button
              type="button"
              onClick={() => {
                setTeamOpen(true);
                setDrawer(false);
              }}
              className="flex h-10 w-full items-center gap-2.5 rounded-xl px-3 text-sm font-medium text-ink transition hover:bg-surface-2"
            >
              <Users className="size-4 text-muted" />
              <span className="flex-1 text-left">Team &amp; Access</span>
            </button>
          )}
        </div>

        {/* Conversations */}
        <p className="px-4 pb-1.5 pt-2 text-[11px] font-semibold uppercase tracking-wider text-muted">Recent research</p>
        <nav className="thin-scroll min-h-0 flex-1 overflow-y-auto px-2.5 pb-3" aria-label="Conversations">
          {conversations === null ? (
            <div className="space-y-1.5 px-1 pt-1">
              {[0, 1, 2, 3].map((i) => (
                <div key={i} className="skeleton h-9" />
              ))}
            </div>
          ) : conversations.length === 0 ? (
            <p className="px-2 py-3 text-xs text-muted">No conversations in this workspace yet.</p>
          ) : (
            <ul className="space-y-0.5">
              {conversations.map((c) => (
                <li key={c.id}>
                  {confirmId === c.id ? (
                    <div className="fade flex h-10 items-center justify-between gap-2 rounded-xl bg-danger-soft px-2.5 text-xs">
                      <span className="text-danger">Delete?</span>
                      <span className="flex gap-1">
                        <button type="button" onClick={() => setConfirmId(null)} className="h-7 rounded-lg px-2 text-muted hover:text-ink">
                          No
                        </button>
                        <button type="button" onClick={() => removeConversation(c.id)} className="h-7 rounded-lg bg-danger px-2 font-semibold text-white">
                          Yes
                        </button>
                      </span>
                    </div>
                  ) : (
                    <div
                      className={`group flex h-9 items-center rounded-lg transition ${
                        view === "chat" && c.id === activeId ? "bg-soft text-strong" : "hover:bg-surface-2"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => openChat(c.id)}
                        className="flex h-full min-w-0 flex-1 items-center gap-2.5 px-2.5 text-left"
                      >
                        <MessageSquare className="size-3.5 shrink-0 text-muted" />
                        <span className="min-w-0 flex-1 truncate text-xs font-medium">{c.title}</span>
                        <span className="shrink-0 text-[11px] text-muted">{timeAgo(c.updated_at)}</span>
                      </button>
                      <button
                        type="button"
                        aria-label={`Delete chat ${c.title}`}
                        onClick={() => setConfirmId(c.id)}
                        className="mr-1 grid size-7 shrink-0 place-items-center rounded-md text-muted opacity-100 transition hover:bg-danger-soft hover:text-danger md:opacity-0 md:group-hover:opacity-100 md:focus:opacity-100"
                      >
                        <Trash2 className="size-3.5" />
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
          {convError && <p role="alert" className="mt-2 rounded-lg bg-danger-soft px-3 py-2 text-xs text-danger">{convError}</p>}
        </nav>

        {/* Footer: Account + Theme Toggle */}
        <div className="flex items-center gap-1.5 border-t border-line p-2.5">
          <button
            type="button"
            onClick={() => setAccount(true)}
            className="flex min-w-0 flex-1 items-center gap-2.5 rounded-xl px-2 py-1.5 text-left transition hover:bg-surface-2"
            aria-label="Account"
          >
            <span className="grid size-8 shrink-0 place-items-center rounded-full bg-soft font-display text-xs font-bold text-strong">
              {(user.name || user.email).charAt(0).toUpperCase()}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-xs font-semibold">{user.name || "Account"}</span>
              <span className="block truncate text-[11px] text-muted">{user.email}</span>
            </span>
          </button>
          <button
            type="button"
            onClick={onToggleTheme}
            aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
            className="grid size-9 shrink-0 place-items-center rounded-xl text-muted transition hover:bg-surface-2 hover:text-ink"
          >
            {theme === "dark" ? <Sun className="size-4" /> : <Moon className="size-4" />}
          </button>
        </div>
      </aside>

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-13 shrink-0 items-center gap-2 border-b border-line bg-surface/80 px-3 backdrop-blur-md md:px-5">
          <button type="button" onClick={() => setDrawer(true)} aria-label="Open menu" className="grid size-9 place-items-center rounded-lg text-ink hover:bg-surface-2 md:hidden">
            <Menu className="size-5" />
          </button>
          <h1 className="min-w-0 flex-1 truncate font-display text-sm font-semibold">
            {view === "docs" ? "Knowledge Base" : activeTitle || "New research"}
          </h1>
          {activeWorkspace && (
            <span className="hidden rounded-full border border-line bg-surface-2 px-2.5 py-0.5 text-[11px] font-medium text-muted sm:inline-block">
              {activeWorkspace.name}
            </span>
          )}
          <button type="button" onClick={() => openChat(null)} aria-label="New research" className="grid size-9 place-items-center rounded-lg text-primary hover:bg-surface-2 md:hidden">
            <Plus className="size-5" />
          </button>
        </header>

        <div className="min-h-0 flex-1">
          <div className={view === "chat" ? "h-full" : "hidden"}>
            <Chat
              key={`${activeWsId}-${chatKey}`}
              conversationId={activeId}
              documents={readyDocs}
              totalDocs={docs ? docs.length : null}
              onCreated={handleCreated}
              onTitle={handleTitle}
              onDone={loadConversations}
              onOpenDocs={() => setView("docs")}
            />
          </div>
          {view === "docs" && (
            <Documents
              docs={docs}
              error={docsError}
              reload={reloadDocs}
              role={activeWorkspace?.role || "viewer"}
            />
          )}
        </div>
      </main>

      {account && <AccountModal user={user} onClose={() => setAccount(false)} />}
      {teamOpen && activeWorkspace && (
        <TeamModal workspace={activeWorkspace} currentUserId={user.id} onClose={() => setTeamOpen(false)} />
      )}
    </div>
  );
}

export default function App() {
  const session = useSession();
  const { theme, toggle } = useTheme();
  return session ? (
    <WorkspaceShell key={session.user.id} session={session} theme={theme} onToggleTheme={toggle} />
  ) : (
    <Auth />
  );
}    