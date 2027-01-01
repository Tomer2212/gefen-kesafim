import axios from "axios";

// Superadmin "support mode" (backend/support_mode.py): while set, every request carries
// X-Support-Org and the server answers as the owner of that org. Kept per tab (sessionStorage),
// so closing the tab ends it.
const KEY = "gefen_support_org";
const CONFIRMED_KEY = "gefen_support_confirmed";
export const SUPPORT_HEADER = "X-Support-Org";
export const SUPPORT_VISIT_HEADER = "X-Support-Visit";  // groups the private log by visit
// Outward-send categories the superadmin allowed "until exit" (backend support_mode.CATEGORIES).
export const SUPPORT_CONFIRM_HEADER = "X-Support-Confirm-Send";

export function getSupportOrg() {
  try {
    const raw = sessionStorage.getItem(KEY);
    const org = raw ? JSON.parse(raw) : null;
    return org?.org_id ? org : null;
  } catch {
    return null;
  }
}

export function clearSupportOrg() {
  try {
    sessionStorage.removeItem(KEY);
    sessionStorage.removeItem(CONFIRMED_KEY);
  } catch { /* private window */ }
}

export function getConfirmedCategories() {
  try { return JSON.parse(sessionStorage.getItem(CONFIRMED_KEY)) || []; } catch { return []; }
}

export function addConfirmedCategories(categories) {
  const next = [...new Set([...getConfirmedCategories(), ...categories])];
  try { sessionStorage.setItem(CONFIRMED_KEY, JSON.stringify(next)); } catch { /* private window */ }
}

export async function enterSupportOrg(orgId) {
  const previous = getSupportOrg();
  if (previous && previous.org_id !== orgId) {
    try { await axios.post("/signup/support/exit", { org_id: previous.org_id, visit_id: previous.visit_id }); } catch { /* log only */ }
  }
  const res = await axios.post("/signup/support/enter", { org_id: orgId });
  clearSupportOrg();  // a new entry asks again before any outward send
  sessionStorage.setItem(KEY, JSON.stringify({ org_id: res.data.org_id, name: res.data.name, visit_id: res.data.visit_id }));
  // A full reload, so nothing loaded for the superadmin's own org stays on screen.
  window.location.assign("/");
}

export async function exitSupportOrg() {
  const org = getSupportOrg();
  clearSupportOrg();
  if (org) {
    try { await axios.post("/signup/support/exit", { org_id: org.org_id, visit_id: org.visit_id }); } catch { /* log only */ }
  }
  window.location.assign("/super-admin?tab=orgs");
}
