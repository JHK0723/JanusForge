import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import { getWebEnv } from "./env";

let cachedClient: SupabaseClient | null = null;

export function isSupabaseConfigured(): boolean {
  const { supabaseUrl, supabaseAnonKey } = getWebEnv();
  return supabaseUrl.trim().length > 0 && supabaseAnonKey.trim().length > 0;
}

export function getSupabaseClient(): SupabaseClient | null {
  if (!isSupabaseConfigured()) {
    return null;
  }
  if (!cachedClient) {
    const { supabaseUrl, supabaseAnonKey } = getWebEnv();
    cachedClient = createClient(supabaseUrl, supabaseAnonKey);
  }
  return cachedClient;
}
