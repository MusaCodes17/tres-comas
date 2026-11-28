import { useRef, useState } from "react";
import { useImports, usePreviewImport, useRunImport } from "../hooks/useApi.js";
import { formatDecimal, formatMoney } from "../lib/format.js";
import { btnCls, btnSmCls, ErrorText } from "./ui.jsx";

// CSV import panel for one account (F2, UI for T5). Flow: pick a Wealthsimple
// activity CSV, see the server's dry-run preview, then confirm the import.
// The file text lives in component state only: never stored in the browser,
// never logged. The server owns every rule; this panel only shows its answer.
// Amounts and quantities stay strings (INV-9).

function formatTime(iso) {
  return iso ? new Date(iso).toLocaleString() : "";
}

/** Server-reported row errors, one per line, in the danger colour. */
function ErrorList({ errors }) {
  return (
    <ul className="flex flex-col gap-1 text-sm text-danger">
      {errors.map((e, i) => (
        <li key={`${e.line_no}-${i}`}>
          Line {e.line_no} · {e.code} · {e.message}
        </li>
      ))}
    </ul>
  );
}

export default function ImportPanel({ accountId }) {
  const [open, setOpen] = useState(false);
  const [fileName, setFileName] = useState("");
  const [content, setContent] = useState(null);
  const [readError, setReadError] = useState(null);
  const [doneMessage, setDoneMessage] = useState(null);
  const fileRef = useRef(null);

  const imports = useImports(accountId);
  const preview = usePreviewImport(accountId);
  const runImport = useRunImport(accountId);

  const data = preview.data;
  const errors = data?.errors ?? [];
  const canImport =
    !!data && !data.already_imported && errors.length === 0 && data.counts.new > 0 && !runImport.isPending;

  // A 422 from the commit carries the row errors in the parsed body.
  const commitRejected = runImport.error?.status === 422;
  const commitDetail = commitRejected ? runImport.error.payload?.detail : null;

  function resetAll() {
    setFileName("");
    setContent(null);
    setReadError(null);
    preview.reset();
    runImport.reset();
    if (fileRef.current) fileRef.current.value = "";
  }

  async function onPick(e) {
    const file = e.target.files?.[0];
    setDoneMessage(null);
    setReadError(null);
    setContent(null);
    preview.reset();
    runImport.reset();
    if (!file) {
      setFileName("");
      return;
    }
    setFileName(file.name);
    let text;
    try {
      text = await file.text();
    } catch {
      setReadError("Could not read that file.");
      return;
    }
    setContent(text);
    preview.mutate(text);
  }

  function onImport() {
    const n = data.counts.new;
    if (!window.confirm(`Import ${n} new rows from ${fileName} into this account?`)) return;
    runImport.mutate(content, {
      onSuccess: (res) => {
        resetAll();
        setDoneMessage(
          res.already_imported
            ? "This file was already imported."
            : `Imported ${res.rows_new} rows (${res.rows_duplicate} duplicates skipped)`,
        );
      },
    });
  }

  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <h3 className="text-base font-medium">Import CSV</h3>
        <button type="button" className={btnSmCls} aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          {open ? "Hide" : "Show"}
        </button>
      </div>

      {open && (
        <div className="flex flex-col gap-3 rounded border border-muted/30 p-3">
          <label className="flex flex-col gap-1 text-sm text-muted">
            <span>Wealthsimple activity CSV</span>
            <input
              ref={fileRef}
              type="file"
              accept=".csv,text/csv"
              onChange={onPick}
              className="min-h-[44px] text-sm text-fg file:mr-3 file:min-h-[44px] file:rounded file:border file:border-muted/40 file:bg-bg file:px-3 file:text-fg"
            />
          </label>

          {preview.isPending && <p className="text-sm text-muted">Checking file…</p>}
          {readError && <p role="alert" className="text-sm text-danger">{readError}</p>}
          <ErrorText error={preview.error} />

          {doneMessage && (
            <p role="status" className="text-sm text-accent">
              {doneMessage}
            </p>
          )}

          {data && (
            <div className="flex flex-col gap-3">
              <p className="text-sm text-fg">
                {data.counts.new} new · {data.counts.duplicate} duplicate · {data.counts.skipped} skipped ·{" "}
                {data.counts.rejected} rejected
              </p>

              {data.already_imported && <p className="text-sm text-muted">This file was already imported.</p>}

              {errors.length > 0 ? (
                <div className="flex flex-col gap-2">
                  <ErrorList errors={errors} />
                  <p className="text-sm text-muted">
                    Nothing will be imported until every row is fixed. Unknown tickers: add them on the Securities
                    screen, then pick the file again.
                  </p>
                </div>
              ) : (
                <ul className="flex max-h-80 flex-col gap-2 overflow-y-auto">
                  {data.rows.map((r) => {
                    const dup = r.status === "duplicate";
                    return (
                      <li
                        key={r.line_no}
                        className={`rounded border px-3 py-2 text-sm ${
                          dup ? "border-muted/30 text-muted" : "border-muted/50 text-fg"
                        }`}
                      >
                        <div className="flex justify-between gap-2">
                          <span>
                            {r.trade_date} · {r.type}
                            {r.ticker ? ` · ${r.ticker}` : ""}
                          </span>
                          <span>{formatMoney(r.amount, r.currency)}</span>
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-muted">
                          {r.quantity != null && <span>qty {formatDecimal(r.quantity, 4)}</span>}
                          {dup && <span className="rounded border border-muted/50 px-1.5 text-xs">duplicate</span>}
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}

              {data.skipped.length > 0 && (
                <div className="flex flex-col gap-1 text-sm text-muted">
                  <span>Skipped</span>
                  <ul className="flex flex-col gap-1">
                    {data.skipped.map((s, i) => (
                      <li key={`${s.line_no}-${i}`}>
                        Line {s.line_no} · {s.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {!data.already_imported && (
                <button type="button" className={`${btnCls} self-start`} disabled={!canImport} onClick={onImport}>
                  {runImport.isPending ? "Importing…" : `Import ${data.counts.new} new rows`}
                </button>
              )}
            </div>
          )}

          {commitRejected && (
            <div className="flex flex-col gap-2">
              <p role="alert" className="text-sm text-danger">
                {commitDetail?.message ?? "Nothing was imported."}
              </p>
              <ErrorList errors={commitDetail?.errors ?? []} />
            </div>
          )}
          {!commitRejected && <ErrorText error={runImport.error} />}

          <div className="flex flex-col gap-2 border-t border-muted/30 pt-3">
            <h4 className="text-sm font-medium text-muted">Past imports</h4>
            {imports.isPending && <p className="text-sm text-muted">Loading…</p>}
            <ErrorText error={imports.error} />
            {imports.data && imports.data.length === 0 && <p className="text-sm text-muted">No imports yet.</p>}
            <ul className="flex flex-col gap-2">
              {imports.data?.map((b) => (
                <li key={b.id} className="rounded border border-muted/30 px-3 py-2 text-sm">
                  <div className="flex justify-between gap-2">
                    <span>{formatTime(b.created_at)}</span>
                    <span className="text-muted">{b.status}</span>
                  </div>
                  <div className="text-muted">
                    {b.rows_new} new · {b.rows_duplicate} duplicate
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </section>
  );
}
