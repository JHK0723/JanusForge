export interface WebEnv {
  apiUrl: string;
  supabaseUrl: string;
  supabaseAnonKey: string;
}

// With no VITE_API_URL, `npm run dev` calls the API on its own origin ("/v1/..."),
// which the Vite dev-server proxy in vite.config.ts forwards to 127.0.0.1:8000.
// A production build without VITE_API_URL keeps the old local default.
const DEFAULT_API_URL = import.meta.env.DEV ? "" : "http://127.0.0.1:8000";

export function getWebEnv(): WebEnv {
  return {
    apiUrl: (import.meta.env.VITE_API_URL ?? DEFAULT_API_URL).replace(/\/+$/, ""),
    supabaseUrl: import.meta.env.VITE_SUPABASE_URL ?? "",
    supabaseAnonKey: import.meta.env.VITE_SUPABASE_ANON_KEY ?? "",
  };
}
