// The answers of an ambiguous call ("which school?" / "which contact?") — shared by
// AmbiguousCallPopup and the bell (NotificationsPage), so both ask the same question.
// candidate_contacts (2026-12-17) = one option per person (school + name); older rows have only
// candidate_schools, which could list one school twice — those are de-duplicated here.

export function ambiguousCallOptions(data) {
  const contacts = data?.candidate_contacts || [];
  const seen = new Map();
  for (const s of data?.candidate_schools || []) {
    if (s?.id && !seen.has(s.id)) seen.set(s.id, s);
  }
  const schools = [...seen.values()];
  const oneSchool = schools.length === 1;
  // "Who?" only when one school has several people on the number; one person per school is the
  // classic "which school?" (buttons named by school, as before).
  const perSchool = new Map();
  for (const c of contacts) perSchool.set(c.school_id, (perSchool.get(c.school_id) || 0) + 1);
  const askContact = [...perSchool.values()].some(n => n > 1);

  if (askContact) {
    return {
      askContact: true,
      oneSchool,
      schoolName: oneSchool ? schools[0].name : "",
      options: contacts.map(c => ({
        key: c.key,
        schoolId: c.school_id,
        label: c.name,
        sub: [c.role, oneSchool ? "" : c.school_name].filter(Boolean).join(" · "),
        body: { school_id: c.school_id, contact_key: c.key },
        doneText: oneSchool ? `השיחה נשמרה על ${c.name}` : `השיחה שויכה ל${c.school_name}`,
      })),
    };
  }
  return {
    askContact: false,
    oneSchool,
    schoolName: oneSchool ? schools[0].name : "",
    options: schools.map(s => ({
      key: s.id,
      schoolId: s.id,
      label: s.name,
      sub: "",
      body: { school_id: s.id },
      doneText: `השיחה שויכה ל${s.name}`,
    })),
  };
}

export function ambiguousCallQuestion({ askContact, oneSchool, schoolName }, phoneDisplay) {
  if (askContact && oneSchool) {
    return `המספר ${phoneDisplay || ""} שמור אצל כמה אנשי קשר בבית הספר ${schoolName}. מיהו איש הקשר שאיתו דיברת?`
      .replace("המספר  ", "המספר ");
  }
  if (askContact) return "המספר שמור אצל כמה אנשי קשר בכמה בתי ספר. עם מי דיברת?";
  return "איש הקשר משויך לכמה בתי ספר. בחר/י את בית הספר שאליו שייכת השיחה:";
}
