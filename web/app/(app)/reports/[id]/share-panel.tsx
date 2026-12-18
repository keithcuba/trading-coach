"use client";

import { useActionState } from "react";
import { createShareLinkAction, revokeShareLinkAction, type ShareState } from "./actions";

type Link = { id: string; createdAt: string };

export function SharePanel({ reportId, links }: { reportId: string; links: Link[] }) {
  const [state, create, pending] = useActionState<ShareState>(createShareLinkAction.bind(null, reportId), {});
  const url = state.token && typeof window !== "undefined" ? `${window.location.origin}/s/${state.token}` : null;

  return (
    <section aria-labelledby="share" className="no-print">
      <h2 id="share">Share</h2>
      <p className="hint">
        A private link shows this report read-only to anyone who has it, for example a mentor. You can revoke it at any
        time.
      </p>
      <form action={create} aria-label="Create share link">
        <button type="submit" disabled={pending}>
          Create share link
        </button>
      </form>
      {state.error && (
        <p role="alert" className="error">
          {state.error}
        </p>
      )}
      {url && (
        <div role="status">
          <p>Copy this link now; it won&apos;t be shown again.</p>
          <input aria-label="New share link" readOnly value={url} size={60} onFocus={(e) => e.currentTarget.select()} />
        </div>
      )}
      {links.length > 0 && (
        <ul aria-label="Active share links">
          {links.map((l) => (
            <li key={l.id}>
              <form action={revokeShareLinkAction.bind(null, reportId, l.id)} className="actions">
                <span>Link created {l.createdAt}</span>
                <button type="submit">Revoke</button>
              </form>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
