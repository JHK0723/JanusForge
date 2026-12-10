export interface WebEnv {
  apiUrl: string;
  supabaseUrl: string;
  supabaseAnonKey: string;
}

export function getWebEnv(): WebEnv {
  return {
    apiUrl: (import.meta.env.VITE_API_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, ""),
    supabaseUrl: import.meta.env.VITE_SUPABASE_URL ?? "",
    supabaseAnonKey: import.meta.env.VITE_SUPABASE_ANON_KEY ?? "",
  };
}
