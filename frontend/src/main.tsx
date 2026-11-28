import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { isTransientFailure } from "./api/client";
import { App } from "./app";
import "./styles.css";

const RETRIES_ON_TRANSIENT_FAILURE = 1;

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (failureCount, error) =>
        failureCount < RETRIES_ON_TRANSIENT_FAILURE && isTransientFailure(error),
    },
  },
});

const root = document.getElementById("root");
if (!root) {
  throw new Error("Missing #root element");
}

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  </StrictMode>,
);
