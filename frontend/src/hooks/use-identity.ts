import { useCallback, useSyncExternalStore } from "react";

import type { Identity } from "../api/client";

const USER_PARAM = "user";
const WORKSPACE_PARAM = "workspace";

function subscribe(onChange: () => void): () => void {
  window.addEventListener("popstate", onChange);
  return () => window.removeEventListener("popstate", onChange);
}

function readSearch(): string {
  return window.location.search;
}

export function useIdentity(): [Identity | null, (identity: Identity) => void] {
  const search = useSyncExternalStore(subscribe, readSearch);
  const params = new URLSearchParams(search);
  const userId = params.get(USER_PARAM)?.trim() ?? "";
  const workspaceId = params.get(WORKSPACE_PARAM)?.trim() ?? "";
  const identity = userId && workspaceId ? { userId, workspaceId } : null;

  const setIdentity = useCallback((next: Identity) => {
    const url = new URL(window.location.href);
    url.searchParams.set(USER_PARAM, next.userId);
    url.searchParams.set(WORKSPACE_PARAM, next.workspaceId);
    window.history.replaceState(null, "", url);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, []);

  return [identity, setIdentity];
}
