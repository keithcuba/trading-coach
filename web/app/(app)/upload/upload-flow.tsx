"use client";

import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { PARSER_LABELS, WORKER_PARSERS, checkFiles } from "@/lib/upload";
import type { Preview } from "@/lib/worker";
import { analyzeUpload, previewUpload, type AnalyzeState, type SavedMap } from "./actions";
import { AccountsStep } from "./accounts-step";
import { ColumnMapper } from "./column-mapper";
import { PreviewPanel } from "./preview-panel";

/**
 * The upload flow: choose files -> preview (re-run on a time-zone change) or the
 * column mapper -> confirm -> new accounts if any -> the report page. The files
 * stay in the browser and are sent with each step; nothing is stored until
 * confirm, and the server never keeps the raw files.
 */
type Step =
  | { kind: "choose" }
  | { kind: "mapping"; header: string[]; fits: SavedMap[] }
  | { kind: "preview"; preview: Preview; newAccounts: string[] }
  | { kind: "accounts"; preview: Preview; state: Extract<AnalyzeState, { status: "needs_accounts" }> };

export function UploadFlow(props: { defaultPlatform: string; savedMaps: SavedMap[]; timeZones: string[] }) {
  const router = useRouter();
  const [files, setFiles] = useState<File[]>([]);
  const [platform, setPlatform] = useState(props.defaultPlatform);
  const [savedMaps, setSavedMaps] = useState(props.savedMaps);
  const [sourceTz, setSourceTz] = useState<string | null>(null);
  const [step, setStep] = useState<Step>({ kind: "choose" });
  const [error, setError] = useState<string | null>(null);
  const [retryUploadId, setRetryUploadId] = useState<string | null>(null);
  const [pending, startTransition] = useTransition();

  const filesForm = (fields: Record<string, string>) => {
    const fd = new FormData();
    for (const f of files) fd.append("files", f, f.name);
    for (const [k, v] of Object.entries(fields)) fd.set(k, v);
    return fd;
  };

  const reset = () => {
    setStep({ kind: "choose" });
    setSourceTz(null);
    setError(null);
    setRetryUploadId(null);
  };

  const runPreview = (opts: { platform: string; tz: string | null }) => {
    setError(null);
    startTransition(async () => {
      const res = await previewUpload(filesForm({ platform: opts.platform, source_tz: opts.tz ?? "" }));
      if (res.status === "error") {
        setError(res.message);
      } else if (res.status === "needs_mapping") {
        setStep({ kind: "mapping", header: res.header, fits: res.savedMaps });
      } else {
        setSourceTz(res.preview.source_tz);
        setStep({ kind: "preview", preview: res.preview, newAccounts: res.newAccounts });
      }
    });
  };

  const handleAnalyze = (res: AnalyzeState, preview: Preview) => {
    if (res.status === "queued") {
      router.push(`/reports/${res.reportId}`);
    } else if (res.status === "needs_accounts") {
      setRetryUploadId(res.uploadId);
      setStep({ kind: "accounts", preview, state: res });
    } else {
      setError(res.message);
      setRetryUploadId(res.uploadId ?? null);
    }
  };

  const confirm = (preview: Preview) => {
    setError(null);
    startTransition(async () => {
      const fields: Record<string, string> = retryUploadId
        ? { platform, upload_id: retryUploadId }
        : { platform, preview_platform: preview.platform, source_tz: sourceTz ?? preview.source_tz };
      handleAnalyze(await analyzeUpload(filesForm(fields)), preview);
    });
  };

  const submitAccounts = (preview: Preview, uploadId: string, accountFields: FormData) => {
    setError(null);
    startTransition(async () => {
      const fd = filesForm({ platform, upload_id: uploadId });
      for (const [k, v] of accountFields.entries()) if (typeof v === "string") fd.set(k, v);
      handleAnalyze(await analyzeUpload(fd), preview);
    });
  };

  const locked = step.kind === "accounts" || retryUploadId !== null;

  return (
    <>
      <form
        aria-label="Choose files"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          const problem = checkFiles(files);
          if (problem) return setError(problem);
          setSourceTz(null);
          runPreview({ platform, tz: null });
        }}
      >
        <fieldset disabled={pending || locked}>
          <legend>Your export</legend>
          <div className="field">
            <label htmlFor="upload-platform">Platform</label>
            <select
              id="upload-platform"
              value={platform}
              onChange={(e) => {
                setPlatform(e.target.value);
                reset();
              }}
            >
              <option value="auto">Detect automatically</option>
              {WORKER_PARSERS.map((p) => (
                <option key={p} value={p}>
                  {PARSER_LABELS[p]}
                </option>
              ))}
              {savedMaps.map((m) => (
                <option key={m.id} value={`map:${m.id}`}>
                  Saved mapping: {m.name}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="upload-files">Fills export (CSV)</label>
            <span id="upload-files-hint" className="hint">
              One or more .csv files, up to 20 MB each.
            </span>
            <input
              id="upload-files"
              type="file"
              accept=".csv,text/csv"
              multiple
              aria-describedby="upload-files-hint"
              onChange={(e) => {
                const chosen = Array.from(e.target.files ?? []);
                setFiles(chosen);
                reset();
                if (chosen.length) setError(checkFiles(chosen));
              }}
            />
          </div>
          <div className="actions">
            <button type="submit">Preview</button>
            <span role="status">{pending ? "Working…" : ""}</span>
          </div>
        </fieldset>
      </form>

      {error && (
        <div role="alert" className="error">
          {error}
        </div>
      )}

      {step.kind === "mapping" && (
        <ColumnMapper
          header={step.header}
          fits={step.fits}
          disabled={pending}
          onUseSaved={(id) => {
            setPlatform(`map:${id}`);
            runPreview({ platform: `map:${id}`, tz: null });
          }}
          onSaved={(map) => {
            setSavedMaps((ms) => [...ms, map].sort((a, b) => a.name.localeCompare(b.name)));
            setPlatform(`map:${map.id}`);
            runPreview({ platform: `map:${map.id}`, tz: null });
          }}
        />
      )}

      {(step.kind === "preview" || step.kind === "accounts") && (
        <PreviewPanel
          preview={step.preview}
          newAccounts={step.kind === "preview" ? step.newAccounts : []}
          timeZones={props.timeZones}
          sourceTz={sourceTz ?? step.preview.source_tz}
          disabled={pending || locked}
          onTzChange={(tz) => {
            setSourceTz(tz);
            runPreview({ platform, tz });
          }}
          onConfirm={() => confirm(step.preview)}
          confirmLabel={retryUploadId && step.kind !== "accounts" ? "Try again" : "Confirm and analyze"}
          confirmDisabled={pending || step.kind === "accounts"}
        />
      )}

      {step.kind === "accounts" && (
        <AccountsStep
          key={step.state.errors ? JSON.stringify(step.state.errors) : step.state.uploadId}
          state={step.state}
          disabled={pending}
          onSubmit={(fd) => submitAccounts(step.preview, step.state.uploadId, fd)}
        />
      )}

      {step.kind !== "choose" && (
        <p>
          <button type="button" onClick={reset} disabled={pending}>
            Start over
          </button>
        </p>
      )}
    </>
  );
}
