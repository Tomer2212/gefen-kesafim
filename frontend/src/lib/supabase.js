import { createClient } from '@supabase/supabase-js'

// The page's hash as it arrived — read before createClient, which consumes an auth hash
// (#access_token…&type=invite) and clears it. SetPasswordPage uses it to know it came from an invite.
export const initialUrlHash = typeof window !== "undefined" ? window.location.hash : "";

const supabaseUrl = import.meta.env.VITE_SUPABASE_URL
const supabaseAnonKey = import.meta.env.VITE_SUPABASE_ANON_KEY

export const supabase = createClient(supabaseUrl, supabaseAnonKey, {
  auth: {
    autoRefreshToken: true,
    persistSession: true,
    detectSessionInUrl: true,
  },
})
