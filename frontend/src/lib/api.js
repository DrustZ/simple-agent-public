// Vite build-time override for deployments; the global hook is used by the
// live system-E2E harness before modules are imported.
export const API_URL =
  globalThis.__MEDAI_API_URL__ || import.meta.env?.VITE_API_URL || 'http://localhost:8000'
