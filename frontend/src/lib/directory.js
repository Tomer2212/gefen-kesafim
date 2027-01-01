import axios from "axios";

// The org's private copy of a national-directory school ("מאגר בתי ספר"): returns the
// existing copy, or creates one (status "directory" — hidden from every list). Throws an
// Error with a Hebrew message on failure.
// `view`: opened from a browsing screen (not while adding / picking) — in the superadmin's support
// mode the server then creates nothing and refuses a school the org never opened.
export async function adoptDirectorySchool(directoryId, { view = false } = {}) {
  try {
    const res = await axios.post(`/directory/schools/${directoryId}/adopt`, null, view ? { params: { view: true } } : undefined);
    return res.data.school_id;
  } catch (err) {
    const detail = err?.response?.data?.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    throw new Error(message || "לא ניתן לפתוח את בית הספר מהמאגר. נסו שוב.");
  }
}

export const DIRECTORY_TAG_LABELS = {
  client: "לקוח",
  met: "היו פגישות",
};

export const DIRECTORY_TAG_CLASSES = {
  client: "bg-emerald-50 text-emerald-700 border-emerald-200",
  met: "bg-blue-50 text-blue-700 border-blue-200",
};
