/** Server-generated, catalog-backed visual cues; no arbitrary image URLs. */
export type PresentationFrame = {
  product_id: string;
  view: "photo" | "layers";
  ingredient_index: number | null;
  narration: string;
};

export type PresentationPlan = {
  id: string;
  steps: PresentationFrame[];
};
