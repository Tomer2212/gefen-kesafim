// "סוג" of a reported row (mirrors backend offline_work_split.KINDS) — the label only, all count
// the same. A row with no kind (saved before it) is "עבודה עצמאית".
export const OFFLINE_KIND_OPTIONS = [
  { value: "offline", label: "עבודה עצמאית" },
  { value: "whatsapp", label: "שיחת וואטסאפ" },
  { value: "zoom", label: "זום" },
  { value: "anydesk", label: "חיבור באנידסק" },
  { value: "other", label: "אחר" },
];

export function offlineKindLabel(kind) {
  return (OFFLINE_KIND_OPTIONS.find(o => o.value === kind) || OFFLINE_KIND_OPTIONS[0]).label;
}
