export function categoryLabel(category: string): string {
  if (category === "burger") return "Hambúrgueres";
  if (category === "drink") return "Bebidas";
  return category;
}

export function normalizeTable(value: string | null): string {
  const label = value?.trim() ?? "";
  if (/^\d+$/.test(label)) {
    if (label.length > 3 || Number(label) < 1) return "";
    return String(Number(label)).padStart(2, "0");
  }
  return /^[A-Za-z0-9][A-Za-z0-9 _-]{0,11}$/.test(label) ? label : "";
}

export function tableLabel(value: string): string {
  return /^\d+$/.test(value) ? `Mesa ${value}` : value;
}

/** Older beverage menus offer ice and citrus in a cup. Other options are independent. */
export function togglePreparation(current: string[], id: string, legacyDrinks: boolean): string[] {
  const selected = new Set(current);
  if (!legacyDrinks) {
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    return [...selected];
  }

  if (selected.has(id)) {
    selected.delete(id);
    if (id === "cup") selected.clear();
    if (id === "lemon") selected.delete("squeezed_lemon");
  } else {
    selected.add(id);
    if (["ice", "lemon", "orange", "squeezed_lemon"].includes(id)) selected.add("cup");
    if (id === "squeezed_lemon") selected.add("lemon");
    if (id === "orange") {
      selected.delete("lemon");
      selected.delete("squeezed_lemon");
    }
    if (id === "lemon" || id === "squeezed_lemon") selected.delete("orange");
  }
  return [...selected];
}
