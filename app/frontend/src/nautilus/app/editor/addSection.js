import { SECTION_TYPES, isCustomSectionType } from "./schema";

// A PRD holds any of the nine standard sections, each once and in standard
// order, plus up to 20 custom sections a person names (shared document spec,
// custom_sections). A standard section's title comes from its type; a custom
// one's is its name, and its type is a random custom_<8 hex> key made once.

export const MAX_CUSTOM_SECTIONS = 20;
export const MAX_CUSTOM_TITLE = 80;

// The standard sections `sections` doesn't have yet, as [type, title].
export function missingSections(sections) {
  const present = new Set(sections.map((section) => section.id));
  return SECTION_TYPES.filter(([type]) => !present.has(type));
}

// `sections` with an empty `type` section in its standard place.
export function withSection(sections, type) {
  const order = SECTION_TYPES.map(([id]) => id);
  const title = Object.fromEntries(SECTION_TYPES)[type];
  const at = sections.findIndex((section) => order.indexOf(section.id) > order.indexOf(type));
  const added = { id: type, title, html: "" };
  return at === -1 ? [...sections, added] : [...sections.slice(0, at), added, ...sections.slice(at)];
}

// `sections` without the one whose id is `id`.
export function withoutSection(sections, id) {
  return sections.filter((section) => section.id !== id);
}

// How many custom sections `sections` holds.
export function customCount(sections) {
  return sections.filter((section) => isCustomSectionType(section.id)).length;
}

// A custom section's name as the spec allows it: one line, no leading or
// trailing spaces, at most 80 characters. "" if nothing is left.
export function cleanTitle(title) {
  return (title ?? "").replace(/\s+/g, " ").trim().slice(0, MAX_CUSTOM_TITLE).trim();
}

// A new custom key that `sections` doesn't use yet.
export function newCustomId(sections, random = randomHex) {
  const used = new Set(sections.map((section) => section.id));
  for (;;) {
    const id = `custom_${random()}`;
    if (!used.has(id)) return id;
  }
}

function randomHex() {
  const bytes = crypto.getRandomValues(new Uint8Array(4));
  return [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

// `sections` with an empty custom section named `title` at the end.
export function withCustomSection(sections, id, title) {
  return [...sections, { id, title: cleanTitle(title), html: "" }];
}

// `sections` with custom section `id` renamed. Its key and place stay.
export function renamedSection(sections, id, title) {
  return sections.map((section) => (section.id === id ? { ...section, title: cleanTitle(title) } : section));
}
