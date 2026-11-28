import { type FormEvent, useId, useState } from "react";

import type { Identity } from "../api/client";
import { identityKey } from "../hooks/use-identity";

const NO_WHITESPACE = "\\S+";

interface IdentityFormProps {
  identity: Identity | null;
  onChange: (identity: Identity) => void;
}

function draftOf(identity: Identity | null) {
  return {
    key: identityKey(identity),
    userId: identity?.userId ?? "",
    workspaceId: identity?.workspaceId ?? "",
  };
}

export function IdentityForm({ identity, onChange }: IdentityFormProps) {
  const userFieldId = useId();
  const workspaceFieldId = useId();
  const [draft, setDraft] = useState(() => draftOf(identity));
  if (draft.key !== identityKey(identity)) {
    setDraft(draftOf(identity));
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onChange({ userId: draft.userId.trim(), workspaceId: draft.workspaceId.trim() });
  }

  return (
    <form className="identity-form" onSubmit={handleSubmit}>
      <div className="field">
        <label htmlFor={userFieldId}>User ID</label>
        <input
          id={userFieldId}
          name="userId"
          value={draft.userId}
          onChange={(event) => setDraft({ ...draft, userId: event.target.value })}
          pattern={NO_WHITESPACE}
          required
        />
      </div>
      <div className="field">
        <label htmlFor={workspaceFieldId}>Workspace ID</label>
        <input
          id={workspaceFieldId}
          name="workspaceId"
          value={draft.workspaceId}
          onChange={(event) => setDraft({ ...draft, workspaceId: event.target.value })}
          pattern={NO_WHITESPACE}
          required
        />
      </div>
      <button type="submit">Open queue</button>
    </form>
  );
}
