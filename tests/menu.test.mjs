import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const source = await readFile(new URL("../lib/mesa/menu.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
});
const { categoryLabel, normalizeTable, tableLabel, togglePreparation } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`
);

test("sections use the restaurant's spelling and display the older category codes", () => {
  assert.equal(categoryLabel("Massas e risotos"), "Massas e risotos");
  assert.equal(categoryLabel("all"), "all");
  assert.equal(categoryLabel("drink"), "Bebidas");
  assert.equal(categoryLabel("burger"), "Hambúrgueres");
});

test("a service point is opened only for an explicit valid number or short label", () => {
  for (const value of [null, "", "0", "000", "1000", "-1", "a/b", "Salão", "123456789012A"]) {
    assert.equal(normalizeTable(value), "");
  }
  assert.equal(normalizeTable("1"), "01");
  assert.equal(normalizeTable("010"), "10");
  assert.equal(normalizeTable("999"), "999");
  for (const location of ["Varanda A", "B1", "pickup-2", "Bar_3"]) {
    assert.equal(normalizeTable(location), location);
    assert.equal(tableLabel(location), location);
  }
  assert.equal(tableLabel("01"), "Mesa 01");
});

test("a cafeteria can use citrus options independently of the older drink menu", () => {
  assert.deepEqual(togglePreparation(["orange"], "lemon", false), ["orange", "lemon"]);
  assert.deepEqual(togglePreparation(["cup", "ice"], "cup", false), ["ice"]);
  assert.deepEqual(togglePreparation(["orange"], "lemon", true), ["lemon", "cup"]);
  assert.deepEqual(togglePreparation(["ice", "cup"], "cup", true), []);
});

test("table and kiosk presentations show the ingredients of the restaurant's own dish", async t => {
  const { createServer } = await import("vite");
  const { createElement } = await import("react");
  const { renderToStaticMarkup } = await import("react-dom/server");
  const vite = await createServer({
    server: { middlewareMode: true, hmr: false },
    appType: "custom",
    logLevel: "error",
  });
  t.after(() => vite.close());
  const { ProductPresentation } = await vite.ssrLoadModule("@/app/components/product-presentation");
  const product = {
    id: "risotto", name: "Risoto de cogumelos", category: "Pratos da estação",
    description: "Arroz arbóreo com cogumelos", ingredients: ["Arroz arbóreo", "Cogumelos"],
    price_cents: 3000, available: true,
  };
  const presentation = {
    product, live: false, assistantName: "Sol", step: 1, stepCount: 3, onStep() {}, onClose() {},
    frame: { product_id: product.id, view: "layers", ingredient_index: 1, narration: "Cogumelos." },
  };
  for (const kiosk of [false, true]) {
    const render = frame => renderToStaticMarkup(createElement(ProductPresentation, { ...presentation, frame, kiosk }));
    const ingredients = render(presentation.frame);
    assert.match(ingredients, /Risoto de cogumelos/);
    assert.match(ingredients, /aria-current="step">Cogumelos</);
    assert.doesNotMatch(ingredients, /burger-layer-svg/);
    const dish = render({ ...presentation.frame, view: "photo", ingredient_index: null });
    assert.match(dish, /product-image-placeholder/);
    assert.doesNotMatch(dish, /<img|FEITO NA BRASA/);
  }
});
