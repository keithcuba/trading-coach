"use client";

import { useActionState } from "react";
import { deleteAllAction, type DeleteState } from "./actions";

export function DeleteForm({ confirmWord }: { confirmWord: string }) {
  const [state, action, pending] = useActionState<DeleteState, FormData>(deleteAllAction, {});
  return (
    <form action={action} aria-label="Delete all data">
      <fieldset disabled={pending}>
        <legend>Confirm</legend>
        {state.error && (
          <p role="alert" className="error">
            {state.error}
          </p>
        )}
        <div className="field">
          <label htmlFor="confirm">Type {confirmWord} to confirm</label>
          <input id="confirm" name="confirm" autoComplete="off" required />
        </div>
        <button type="submit">Delete everything</button>
      </fieldset>
    </form>
  );
}
