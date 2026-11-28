import { useCallback, useSyncExternalStore } from "react";

import type { Identity } from "../api/client";

const USER_PARAM = "user";
const WORKSPACE_PARAM = "workspace";
const listeners = new Set<() => void>();

function subscribe(onChange: () => void): () => void {
  listeners.add(onChange);
  window.addEventListener("popstate", onChange);
  return () => {
    listeners.delete(onChange);
    window.removeEventListener("popstate", onChange);
  };
}

export function identityKey(identity: Identity | null): string {
  return identity ? `${identity.userId}@${identity.workspaceId}` : "";
}

function readSearch(): string {
  return window.location.search;
}

export function useIdentity(): [Identity | null, (identity: Identity) => void] {
  const params = new URLSearchParams(useSyncExternalStore(subscribe, readSearch));
  const userId = params.get(USER_PARAM)?.trim() ?? "";
  const workspaceId = params.get(WORKSPACE_PARAM)?.trim() ?? "";
  const identity = userId && workspaceId ? { userId, workspaceId } : null;

  const setIdentity = useCallback((next: Identity) => {
    const url = new URL(window.location.href);
    url.searchParams.set(USER_PARAM, next.userId);
    url.searchParams.set(WORKSPACE_PARAM, next.workspaceId);
    window.history.pushState(null, "", url);
    listeners.forEach((listener) => listener());
  }, []);

  return [identity, setIdentity];
}
