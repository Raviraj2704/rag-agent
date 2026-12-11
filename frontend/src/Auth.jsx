import { useState } from "react";
import { Eye, EyeOff, FileSearch, LoaderCircle, Quote, ShieldCheck, Sparkles } from "lucide-react";
import * as api from "./api.js";

const inputClass =
  "h-12 w-full rounded-xl border border-line bg-bg px-3.5 text-sm text-ink placeholder:text-muted/70 outline-none transition focus:border-primary focus:ring-4 focus:ring-primary/15";

export default function Auth() {
  const [mode, setMode] = useState("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const isRegister = mode === "register";

  function switchMode(next) {
    setMode(next);
    setError("");
  }

  async function submit(e) {
    e.preventDefault();
    if (busy) return;
    setError("");
    if (isRegister && password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    setBusy(true);
    try {
      if (isRegister) await api.register(email.trim(), password, name.trim());
      else await api.login(email.trim(), password);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <div className="grid min-h-dvh place-items-center bg-bg px-4 py-10">
      <div className="fade w-full max-w-md">
        <div className="mb-7 text-center">
          <div className="mx-auto mb-4 grid size-12 place-items-center rounded-2xl bg-primary text-white shadow-lg shadow-primary/25">
            <Sparkles className="size-6" />
          </div>
          <h1 className="font-display text-2xl font-bold tracking-tight">{api.APP_NAME}</h1>
          <p className="mt-1.5 text-sm text-muted">Enterprise knowledge base with verified citations.</p>
        </div>

        <div className="rounded-2xl border border-line bg-surface p-6 shadow-xl shadow-black/10">
          <div className="mb-5 grid grid-cols-2 rounded-xl bg-surface-2 p-1" role="tablist">
            {[
              ["login", "Sign in"],
              ["register", "Create account"],
            ].map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={mode === id}
                onClick={() => switchMode(id)}
                className={`h-9 rounded-lg text-sm font-medium transition ${
                  mode === id ? "bg-surface text-ink shadow-sm" : "text-muted hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <form onSubmit={submit} className="space-y-4" noValidate>
            {isRegister && (
              <div>
                <label htmlFor="name" className="mb-1.5 block text-xs font-medium text-muted">
                  Full name <span className="opacity-70">(optional)</span>
                </label>
                <input
                  id="name"
                  className={inputClass}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  autoComplete="name"
                  maxLength={100}
                  placeholder="Alex Rivera"
                />
              </div>
            )}

            <div>
              <label htmlFor="email" className="mb-1.5 block text-xs font-medium text-muted">
                Work email
              </label>
              <input
                id="email"
                type="email"
                inputMode="email"
                className={inputClass}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="email"
                autoCapitalize="none"
                required
                placeholder="you@company.com"
              />
            </div>

            <div>
              <label htmlFor="password" className="mb-1.5 block text-xs font-medium text-muted">
                Password
              </label>
              <div className="relative">
                <input
                  id="password"
                  type={show ? "text" : "password"}
                  className={`${inputClass} pr-12`}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete={isRegister ? "new-password" : "current-password"}
                  required
                  maxLength={128}
                  placeholder={isRegister ? "At least 8 characters" : "Enter your password"}
                />
                <button
                  type="button"
                  onClick={() => setShow((s) => !s)}
                  aria-label={show ? "Hide password" : "Show password"}
                  className="absolute right-1.5 top-1.5 grid size-9 place-items-center rounded-lg text-muted hover:text-ink"
                >
                  {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            {error && (
              <p role="alert" className="rounded-xl border border-danger/20 bg-danger-soft px-3.5 py-2.5 text-sm text-danger">
                {error}
              </p>
            )}

            <button
              type="submit"
              disabled={busy || !email || !password}
              className="flex h-11 w-full items-center justify-center gap-2 rounded-xl bg-primary text-sm font-semibold text-white shadow-md shadow-primary/25 transition hover:bg-strong active:scale-[0.99] disabled:opacity-50"
            >
              {busy && <LoaderCircle className="size-4 animate-spin" />}
              {isRegister ? "Create workspace account" : "Sign in"}
            </button>
          </form>
        </div>

        <ul className="mt-6 grid gap-3 text-xs text-muted sm:grid-cols-3">
          {[
            [FileSearch, "PDF, DOCX, XLSX & PPTX"],
            [Quote, "Verified inline citations"],
            [ShieldCheck, "Workspace-level RBAC"],
          ].map(([Icon, text]) => (
            <li key={text} className="flex items-center gap-2 sm:flex-col sm:text-center">
              <Icon className="size-4 shrink-0 text-primary" />
              <span>{text}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}