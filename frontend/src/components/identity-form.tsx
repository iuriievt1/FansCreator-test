import { type FormEvent, useId } from "react";

import type { Identity } from "../api/client";

interface IdentityFormProps {
  identity: Identity | null;
  onChange: (identity: Identity) => void;
}

export function IdentityForm({ identity, onChange }: IdentityFormProps) {
  const userFieldId = useId();
  const workspaceFieldId = useId();

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const userId = String(form.get("userId") ?? "").trim();
    const workspaceId = String(form.get("workspaceId") ?? "").trim();
    if (userId && workspaceId) {
      onChange({ userId, workspaceId });
    }
  }

  return (
    <form
      className="identity-form"
      onSubmit={handleSubmit}
      key={identity ? `${identity.userId}@${identity.workspaceId}` : "none"}
    >
      <div className="field">
        <label htmlFor={userFieldId}>User ID</label>
        <input
          id={userFieldId}
          name="userId"
          defaultValue={identity?.userId ?? ""}
          placeholder="admin_v"
          required
        />
      </div>
      <div className="field">
        <label htmlFor={workspaceFieldId}>Workspace ID</label>
        <input
          id={workspaceFieldId}
          name="workspaceId"
          defaultValue={identity?.workspaceId ?? ""}
          placeholder="ws_verified"
          required
        />
      </div>
      <button type="submit">Open queue</button>
    </form>
  );
}
