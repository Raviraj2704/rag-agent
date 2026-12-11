import { useRef, useState } from "react";
import { CircleAlert, CircleCheck, FileText, LoaderCircle, Trash2, Upload, X } from "lucide-react";
import * as api from "./api.js";

const MAX_MB = 20; // keep in sync with MAX_UPLOAD_MB on the server
const ALLOWED = [".pdf", ".txt", ".md"];

let counter = 0;
const uid = () => `u${Date.now()}-${counter++}`;

export function fmtSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function validate(file) {
  const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  if (!ALLOWED.includes(ext)) return "Only PDF, TXT and MD files are supported.";
  if (file.size === 0) return "This file is empty.";
  if (file.size > MAX_MB * 1024 * 1024) return `File is larger than ${MAX_MB} MB.`;
  return "";
}

function StatusBadge({ doc }) {
  if (doc.status === "ready") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-ok-soft px-2.5 py-1 text-xs font-medium text-ok">
        <CircleCheck className="size-3.5" /> Ready
      </span>
    );
  }
  if (doc.status === "failed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-danger-soft px-2.5 py-1 text-xs font-medium text-danger">
        <CircleAlert className="size-3.5" /> Failed
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-warn-soft px-2.5 py-1 text-xs font-medium text-warn">
      <LoaderCircle className="size-3.5 animate-spin" /> Processing
    </span>
  );
}

export default function Documents({ docs, error, reload }) {
  const [uploads, setUploads] = useState([]);
  const [drag, setDrag] = useState(false);
  const [confirmId, setConfirmId] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [actionError, setActionError] = useState("");
  const inputRef = useRef(null);
  const queue = useRef(Promise.resolve());

  function addFiles(fileList) {
    setActionError("");
    for (const file of Array.from(fileList || [])) {
      const id = uid();
      const problem = validate(file);
      const base = { id, name: file.name, size: file.size, progress: 0 };
      if (problem) {
        setUploads((list) => [...list, { ...base, error: problem }]);
        continue;
      }
      setUploads((list) => [...list, base]);
      // Upload one file at a time so progress bars stay readable and the server isn't flooded.
      queue.current = queue.current.then(() =>
        api
          .uploadDocument(file, (progress) =>
            setUploads((list) => list.map((u) => (u.id === id ? { ...u, progress } : u)))
          )
          .then(async () => {
            await reload();
            setUploads((list) => list.filter((u) => u.id !== id));
          })
          .catch((err) =>
            setUploads((list) => list.map((u) => (u.id === id ? { ...u, error: err.message, progress: 0 } : u)))
          )
      );
    }
    if (inputRef.current) inputRef.current.value = "";
  }

  async function remove(id) {
    setBusyId(id);
    setActionError("");
    try {
      await api.deleteDocument(id);
      setConfirmId(null);
      await reload();
    } catch (err) {
      setActionError(err.message);
    } finally {
      setBusyId(null);
    }
  }

  const loading = docs === null;

  return (
    <div className="h-full overflow-y-auto thin-scroll">
      <div className="mx-auto w-full max-w-3xl px-4 py-6">
        <h2 className="font-display text-2xl font-bold tracking-tight">Documents</h2>
        <p className="mt-1 text-sm text-muted">Upload files, then ask questions about them in chat.</p>

        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDrag(true);
          }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDrag(false);
            addFiles(e.dataTransfer.files);
          }}
          className={`mt-5 rounded-2xl border-2 border-dashed p-6 text-center transition ${
            drag ? "border-primary bg-soft" : "border-line bg-surface"
          }`}
        >
          <div className="mx-auto mb-3 grid size-12 place-items-center rounded-2xl bg-soft text-primary">
            <Upload className="size-6" />
          </div>
          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            className="h-12 rounded-xl bg-primary px-6 text-base font-semibold text-white shadow-lg shadow-primary/25 transition hover:bg-strong active:scale-[0.99]"
          >
            Choose files
          </button>
          <p className="mt-3 text-sm text-muted">
            <span className="hidden md:inline">or drag and drop here · </span>
            PDF, TXT or MD · up to {MAX_MB} MB each
          </p>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept=".pdf,.txt,.md,application/pdf,text/plain,text/markdown"
            className="hidden"
            data-testid="file-input"
            onChange={(e) => addFiles(e.target.files)}
          />
        </div>

        {uploads.length > 0 && (
          <ul className="mt-4 space-y-2" aria-label="Uploads">
            {uploads.map((u) => (
              <li key={u.id} className="fade rounded-2xl border border-line bg-surface p-4">
                <div className="flex items-center gap-3">
                  <FileText className="size-5 shrink-0 text-muted" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{u.name}</p>
                    {u.error ? (
                      <p className="mt-0.5 text-sm text-danger">{u.error}</p>
                    ) : (
                      <p className="mt-0.5 text-xs text-muted">
                        {u.progress >= 100 ? "Finishing…" : `Uploading ${u.progress}%`} · {fmtSize(u.size)}
                      </p>
                    )}
                  </div>
                  {u.error && (
                    <button
                      type="button"
                      aria-label={`Dismiss ${u.name}`}
                      onClick={() => setUploads((list) => list.filter((x) => x.id !== u.id))}
                      className="grid size-10 place-items-center rounded-lg text-muted hover:bg-bg hover:text-ink"
                    >
                      <X className="size-5" />
                    </button>
                  )}
                </div>
                {!u.error && (
                  <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-line">
                    <div className="h-full rounded-full bg-primary transition-all" style={{ width: `${u.progress}%` }} />
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}

        {(error || actionError) && (
          <p role="alert" className="mt-4 rounded-xl bg-danger-soft px-4 py-3 text-sm text-danger">
            {actionError || error}
          </p>
        )}

        <div className="mt-8 flex items-baseline justify-between">
          <h3 className="font-display text-lg font-semibold">Your files</h3>
          {!loading && docs.length > 0 && <span className="text-sm text-muted">{docs.length} total</span>}
        </div>

        {loading ? (
          <div className="mt-3 space-y-2" aria-label="Loading documents">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-[76px]" />
            ))}
          </div>
        ) : docs.length === 0 ? (
          <p className="mt-3 rounded-2xl border border-line bg-surface p-6 text-center text-sm text-muted">
            No documents yet. Upload your first file above.
          </p>
        ) : (
          <ul className="mt-3 space-y-2">
            {docs.map((doc) => (
              <li key={doc.id} className="rounded-2xl border border-line bg-surface p-4">
                <div className="flex items-center gap-3">
                  <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-soft text-primary">
                    <FileText className="size-5" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-semibold">{doc.filename}</p>
                    <p className="mt-0.5 text-xs text-muted">
                      {fmtSize(doc.size_bytes)}
                      {doc.status === "ready" && ` · ${doc.page_count} ${doc.page_count === 1 ? "page" : "pages"}`}
                    </p>
                  </div>
                  <StatusBadge doc={doc} />
                  <button
                    type="button"
                    aria-label={`Delete ${doc.filename}`}
                    onClick={() => setConfirmId(confirmId === doc.id ? null : doc.id)}
                    className="grid size-10 shrink-0 place-items-center rounded-lg text-muted transition hover:bg-danger-soft hover:text-danger"
                  >
                    <Trash2 className="size-[18px]" />
                  </button>
                </div>

                {doc.status === "failed" && doc.error && (
                  <p className="mt-3 rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">{doc.error}</p>
                )}

                {confirmId === doc.id && (
                  <div className="fade mt-3 flex items-center justify-between gap-3 rounded-xl bg-bg px-3 py-2.5">
                    <span className="text-sm">Delete this file and its search data?</span>
                    <span className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => setConfirmId(null)}
                        className="h-10 rounded-lg px-3 text-sm font-medium text-muted hover:text-ink"
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        disabled={busyId === doc.id}
                        onClick={() => remove(doc.id)}
                        className="flex h-10 items-center gap-1.5 rounded-lg bg-danger px-3 text-sm font-semibold text-white disabled:opacity-60"
                      >
                        {busyId === doc.id && <LoaderCircle className="size-4 animate-spin" />}
                        Delete
                      </button>
                    </span>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
