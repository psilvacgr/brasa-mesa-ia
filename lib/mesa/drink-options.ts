import config from "./drink-options.json";
const labels=config.labels as Record<string,string>;
const products=config.products as Record<string,string[]>;
export class DrinkOptionsError extends Error {
 readonly status=400;
 readonly code="INVALID_DRINK_OPTIONS";
}
export function drinkOptionsFor(productId:string){return (products[productId]||[]).map(id=>({id,label:labels[id]}));}
export function drinkOptionsPrompt(productId:string){
 if(productId==="guarana")return "Quer copo à parte, gelo ou uma fruta no copo: limão ou laranja? Também pode ser sem complementos.";
 if(productId==="water"||productId==="sparkling")return "Quer copo à parte, gelo ou limão no copo? O limão também pode ser um pouco espremido. Se preferir, pode ser sem complementos.";
 if(productId==="cola")return "Quer copo à parte, gelo ou limão no copo? Também pode ser sem complementos.";
 return "";
}
export function decorateDrinkProduct<T extends {id:string}>(product:T):T&{drink_options?:{id:string,label:string}[],drink_options_prompt?:string}{
 const {drink_options:_oldOptions,drink_options_prompt:_oldPrompt,...base}=product as T&{drink_options?:unknown,drink_options_prompt?:unknown};
 const options=drinkOptionsFor(product.id);
 return {...base,...(options.length?{drink_options:options,drink_options_prompt:drinkOptionsPrompt(product.id)}:{})} as T;
}
export function normalizeDrinkOptions(productId:string,input:unknown):string[]{
 if(!Array.isArray(input)||input.some(v=>typeof v!=="string"))throw new DrinkOptionsError("Escolha os complementos da bebida usando uma lista de opções válidas.");
 const allowed=products[productId]||[];
 if(input.some(v=>!allowed.includes(v)))throw new DrinkOptionsError("Um dos complementos escolhidos não está disponível para esta bebida.");
 const selected=new Set<string>(input);
 if(selected.has("squeezed_lemon")){selected.add("lemon");selected.add("cup");}
 if(selected.has("ice")||selected.has("lemon")||selected.has("orange"))selected.add("cup");
 if(selected.has("lemon")&&selected.has("orange"))throw new DrinkOptionsError("Escolha limão ou laranja no copo, sem misturar as duas frutas.");
 return allowed.filter(option=>selected.has(option));
}
export function drinkOptionLabels(options:string[]){return options.map(option=>labels[option]).filter(Boolean);}
export function linePreparation(line:{option_labels?:string[],notes?:string}){return [...(line.option_labels||[]),...(line.notes?[line.notes]:[])].join("; ");}
const normalized=(text:string)=>text.normalize("NFD").replace(/[\u0300-\u036f]/g,"").toLowerCase().trim();
export function isDrinkInfoQuestion(text:string){
 const t=normalized(text);
 return text.includes("?")||/^(?:tem|como|qual|quais|quanto|mostra|mostrar|me mostra|foto|o que|existe|voces tem|voce tem)\b/.test(t);
}
/** A deliberately bounded parser for the visibly labelled text demo, not an AI substitute. */
export function parseDrinkPreference(productId:string,text:string,current:string[]=[]):{options:string[]}|null{
 if(!products[productId]||isDrinkInfoQuestion(text))return null;
 const t=normalized(text).replace(/[.!?,;]/g," ").replace(/\s+/g," ").trim();
 if(/^(?:sem (?:nada|complementos|extras)|nenhum(?:a)?|so (?:a )?(?:lata|garrafa|bebida)|puro|pura|natural|dispenso|nao quero (?:nada|complementos|extras))$/.test(t))return{options:[]};
 if(/^(?:(?:pode|quero|vamos) )?(?:seguir|servir|continuar)? ?como esta$/.test(t))return{options:normalizeDrinkOptions(productId,current)};
 if(/^(?:nao(?: obrigado| obrigada)?|nao precisa)$/.test(t))return{options:normalizeDrinkOptions(productId,current.filter(option=>option!=="squeezed_lemon"))};
 if(/^(?:sim|sim por favor|pode|pode sim|pode espremer|sim pode espremer)$/.test(t)&&current.length){
  const options=(productId==="water"||productId==="sparkling")&&current.includes("lemon")?[...current,"squeezed_lemon"]:current;
  return{options:normalizeDrinkOptions(productId,options)};
 }
 const squeezedMention=/\b(?:espremid[oa]|espremer|esprema|espreme)\b/.test(t);
 const squeezedNegative=/\b(?:sem(?: ser)?|nao(?: (?:quero|precisa|preciso|pode))?) (?:espremer|esprema|espreme|espremid[oa])\b/.test(t);
 const mentions:{id:string,word:string,negative:boolean}[]=[];
 for(const [id,word]of [["cup","copo"],["ice","gelo"],["lemon","limao"],["orange","laranja"]]){
  if(!new RegExp(`\\b${word}\\b`).test(t))continue;
  const negative=new RegExp(`\\b(?:sem|nao(?:\\s+(?:quero|preciso|precisa|pode|coloca|colocar))?)(?:\\s+(?:de|o|a|um|uma))?\\s+(?:(?:gelo|limao|laranja|copo)\\s*(?:,|e|nem)\\s*)*${word}\\b`).test(t);
  mentions.push({id,word,negative});
 }
 if(!mentions.length){
  if(squeezedNegative)return{options:normalizeDrinkOptions(productId,current.filter(option=>option!=="squeezed_lemon"))};
  if(squeezedMention)return{options:normalizeDrinkOptions(productId,[...current,"squeezed_lemon"])};
  return null;
 }
 const positive=new Set(mentions.filter(m=>!m.negative).map(m=>m.id));
 if(positive.has("lemon")&&squeezedMention&&!squeezedNegative)positive.add("squeezed_lemon");
 if(positive.has("orange")&&positive.has("lemon"))throw new DrinkOptionsError("Você prefere limão ou laranja? Escolha somente uma fruta para o copo.");
 const result=new Set<string>(/\b(?:so|apenas|somente)\b/.test(t)?[]:current);
 if(squeezedNegative)result.delete("squeezed_lemon");
 if(positive.has("orange")){result.delete("lemon");result.delete("squeezed_lemon");}
 if(positive.has("lemon"))result.delete("orange");
 for(const mention of mentions){if(mention.negative){result.delete(mention.id);if(mention.id==="lemon")result.delete("squeezed_lemon");}else result.add(mention.id);}
 for(const option of positive)result.add(option);
 if(mentions.some(m=>m.id==="cup"&&m.negative)&&[...result].some(v=>["ice","lemon","orange","squeezed_lemon"].includes(v)))throw new DrinkOptionsError("Para servir gelo ou fruta é necessário um copo. Você prefere com copo ou sem esses complementos?");
 return{options:normalizeDrinkOptions(productId,[...result])};
}
