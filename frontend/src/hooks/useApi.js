import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../services/api.js";

// All React Query hooks live in this file.

/** Backend liveness. Resolves to the parsed /health payload. */
export function useHealth() {
  return useQuery({ queryKey: ["health"], queryFn: api.health });
}

/** Session probe. A 401 is an answer, not a failure to retry. */
export function useMe() {
  return useQuery({
    queryKey: ["me"],
    queryFn: api.me,
    retry: false,
    staleTime: 60_000,
  });
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: ["login"],
    mutationFn: (password) => api.login(password),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["me"] }),
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: api.logout,
    onSettled: () => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
      qc.invalidateQueries({ queryKey: ["me"] });
    },
  });
}

export function useAccounts() {
  return useQuery({ queryKey: ["accounts"], queryFn: api.listAccounts });
}

export function useCreateAccount() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body) => api.createAccount(body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["accounts"] }),
  });
}

export function useUpdateAccount() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, patch }) => api.updateAccount(id, patch),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["accounts"] }),
  });
}

export function useSecurities() {
  return useQuery({ queryKey: ["securities"], queryFn: api.listSecurities });
}

export function useCreateSecurity() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body) => api.createSecurity(body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["securities"] }),
  });
}

export function useConnections() {
  return useQuery({ queryKey: ["connections"], queryFn: api.listConnections });
}

export function useConnectionLog(id, { enabled = true } = {}) {
  return useQuery({
    queryKey: ["connections", id, "log"],
    queryFn: () => api.connectionLog(id),
    enabled,
  });
}

export function useSetConnectionEnabled() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, enabled }) => api.setConnectionEnabled(id, enabled),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["connections"] }),
  });
}

export function useTransactions(accountId) {
  return useQuery({
    queryKey: ["transactions", accountId],
    queryFn: () => api.listTransactions(accountId),
  });
}

export function usePositions(accountId, { includeClosed = false } = {}) {
  return useQuery({
    queryKey: ["positions", accountId, includeClosed],
    queryFn: () => api.listPositions(accountId, { includeClosed }),
  });
}

function useLedgerInvalidation(accountId) {
  const qc = useQueryClient();
  return () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: ["transactions", accountId] }),
      qc.invalidateQueries({ queryKey: ["positions", accountId] }),
    ]);
}

export function useImports(accountId) {
  return useQuery({
    queryKey: ["imports", accountId],
    queryFn: () => api.listImports(accountId),
  });
}

/** Dry run of a CSV import. Writes nothing; the result drives the preview. */
export function usePreviewImport(accountId) {
  return useMutation({
    mutationFn: (content) => api.previewImport(accountId, content),
  });
}

/** Commits an import, then refreshes the ledger views and the import history. */
export function useRunImport(accountId) {
  const qc = useQueryClient();
  const invalidateLedger = useLedgerInvalidation(accountId);
  return useMutation({
    mutationFn: (content) => api.runImport(accountId, content),
    onSuccess: () =>
      Promise.all([
        invalidateLedger(),
        qc.invalidateQueries({ queryKey: ["imports", accountId] }),
      ]),
  });
}

export function useCreateTransaction(accountId) {
  const invalidate = useLedgerInvalidation(accountId);
  return useMutation({
    mutationFn: (body) => api.createTransaction(accountId, body),
    onSuccess: invalidate,
  });
}

export function useVoidTransaction(accountId) {
  const invalidate = useLedgerInvalidation(accountId);
  return useMutation({
    mutationFn: (id) => api.voidTransaction(id),
    onSuccess: invalidate,
  });
}

export function useReplaceTransaction(accountId) {
  const invalidate = useLedgerInvalidation(accountId);
  return useMutation({
    mutationFn: ({ id, body }) => api.replaceTransaction(id, body),
    onSuccess: invalidate,
  });
}
