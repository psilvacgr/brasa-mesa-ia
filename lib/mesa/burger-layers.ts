export type IngredientShape = "bread" | "beef" | "double-beef" | "veggie" | "cheese" | "cheddar" | "lettuce" | "tomato" | "onion" | "caramelized-onion" | "bacon" | "sauce" | "barbecue" | "herb-sauce" | "other";

/** Only the artwork is inferred. Ingredient names and ordering stay in the catalog. */
export function ingredientShape(ingredient: string): IngredientShape {
  const name = ingredient.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  if (name.includes("pao")) return "bread";
  if (name.includes("hamburguer") && name.includes("grao-de-bico")) return "veggie";
  if (name.includes("hamburguer") && name.includes("dois")) return "double-beef";
  if (name.includes("hamburguer")) return "beef";
  if (name.includes("cheddar")) return "cheddar";
  if (name.includes("queijo")) return "cheese";
  if (name.includes("alface")) return "lettuce";
  if (name.includes("tomate")) return "tomato";
  if (name.includes("cebola") && name.includes("caramelizada")) return "caramelized-onion";
  if (name.includes("cebola")) return "onion";
  if (name.includes("bacon")) return "bacon";
  if (name.includes("barbecue")) return "barbecue";
  if (name.includes("molho") && name.includes("ervas")) return "herb-sauce";
  if (name.includes("molho")) return "sauce";
  return "other";
}

export function ingredientLabelLines(label: string): string[] {
  const words = label.split(/\s+/), lines: string[] = [];
  let current = "";
  for (const word of words) {
    if (current && `${current} ${word}`.length > 25) { lines.push(current); current = word; }
    else current = current ? `${current} ${word}` : word;
  }
  if (current) lines.push(current);
  return lines;
}
