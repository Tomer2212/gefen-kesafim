// One phone number on several contacts of one card — asked before saving (2026-12-17).
// The calls system matches a call to a contact by its number: one person under several roles is
// fine (the call is simply theirs), but two different names on one number make every call from
// it ask "who did you talk to?". Shared by SchoolPage, AddSchoolPage, AdminPage and ClientPage.

const ROLE_FIELDS = [
  { kind: "principal", label: "מנהל/ת", name: "principal_name", phone: "principal_phone" },
  { kind: "principal", label: "מנהל/ת חט\"ב", name: "principal_chativa_name", phone: "principal_chativa_phone", chativa: "principal_same_person" },
  { kind: "secretary", label: "מנהלנ/ית", name: "secretary_name", phone: "secretary_phone" },
  { kind: "secretary", label: "מנהלנ/ית חט\"ב", name: "secretary_chativa_name", phone: "secretary_chativa_phone", chativa: "secretary_same_person" },
  { kind: "finance", label: "אחראי/ת כספים", name: "finance_contact_name", phone: "finance_contact_phone" },
  { kind: "finance", label: "אחראי/ת כספים חט\"ב", name: "finance_contact_chativa_name", phone: "finance_contact_chativa_phone", chativa: "finance_same_person" },
];

// Same normalization as the server (calls_router._phone_suffix): digits, no 972, no leading zeros.
function phoneKey(phone) {
  let d = String(phone || "").replace(/\D/g, "");
  if (d.startsWith("972")) d = d.slice(3);
  return d.replace(/^0+/, "");
}

const cleanName = n => String(n || "").trim().replace(/\s+/g, " ");

function contactEntries(form) {
  if (!form) return [];
  const out = [];
  const sixYear = form.stage === "sheshshnati";
  for (const f of ROLE_FIELDS) {
    // A חט"ב row counts only where it is really its own row (six-year, not "same person").
    if (f.chativa && (!sixYear || form[f.chativa])) continue;
    out.push({ kind: f.kind, role: f.label, name: cleanName(form[f.name]), phone: form[f.phone] });
  }
  (form.extra_contacts || []).forEach((ec, i) => {
    out.push({ kind: `extra:${i}`, role: cleanName(ec?.role) || "איש קשר נוסף", name: cleanName(ec?.name), phone: ec?.phone });
  });
  return out.filter(e => e.name && phoneKey(e.phone).length >= 8);
}

function groupByPhone(form) {
  const groups = new Map();
  for (const e of contactEntries(form)) {
    const k = phoneKey(e.phone);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(e);
  }
  return groups;
}

function displayPhone(phone) {
  const d = String(phone || "").replace(/\D/g, "");
  return d.length === 10 ? `${d.slice(0, 3)}-${d.slice(3)}` : d.length === 9 ? `${d.slice(0, 2)}-${d.slice(2)}` : String(phone || "");
}

/**
 * The repeated numbers worth asking about before saving `after` (a card form; ClientPage passes
 * {extra_contacts}). Different names on one number: always, until fixed. One name under several
 * roles: only when this edit created it, and never a role with its own חט"ב row (expected).
 * Returns [{phone, people: [{role, name}], differentNames}].
 */
export function duplicatePhonesToConfirm(before, after) {
  const beforeGroups = groupByPhone(before);
  const out = [];
  for (const [k, people] of groupByPhone(after)) {
    if (people.length < 2) continue;
    const differentNames = new Set(people.map(p => p.name)).size > 1;
    if (!differentNames) {
      if (new Set(people.map(p => p.kind)).size < 2) continue;
      if ((beforeGroups.get(k) || []).length >= people.length) continue;
    }
    out.push({ phone: displayPhone(people[0].phone), people: people.map(p => ({ role: p.role, name: p.name })), differentNames });
  }
  return out;
}

/** Identifies one set of answers, so a confirmed save isn't asked again by the next prompt. */
export function duplicatePhonesKey(groups) {
  return JSON.stringify(groups);
}
