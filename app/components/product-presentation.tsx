import { useEffect, useRef } from "react";
import { ArrowLeft, ArrowRight, Check, Flame, LoaderCircle, Mic, MicOff, Volume2, X } from "lucide-react";
import { ProductImage } from "./product-image";
import { categoryLabel } from "@/lib/mesa/menu";
import type { PresentationFrame } from "@/lib/mesa/presentation";
import type { MicrophoneState } from "@/lib/mesa/voice";
import { ingredientLabelLines, ingredientShape, type IngredientShape } from "@/lib/mesa/burger-layers";
import "./product-presentation-kiosk.css";

type PresentationProduct = { id:string; name:string; category:string; ingredients:string[]; image?:string; description:string; price_cents:number; promo_price_cents?:number|null };
type Props = { product:PresentationProduct; frame:PresentationFrame; live:boolean; assistantName:string; step:number; stepCount:number; onStep:(step:number)=>void; onClose:()=>void; kiosk?:boolean; microphoneState?:MicrophoneState; onMicrophoneToggle?:()=>void; microphoneDisabled?:boolean };
const currency = new Intl.NumberFormat("pt-BR", {style:"currency", currency:"BRL"});

export function ProductPresentation({product,frame,live,assistantName,step,stepCount,onStep,onClose,kiosk=false,microphoneState="off",onMicrophoneToggle,microphoneDisabled=false}:Props) {
  const panel = useRef<HTMLElement>(null), close = useRef<HTMLButtonElement>(null), dismiss = useRef(onClose);
  dismiss.current = onClose;
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    close.current?.focus();
    const keyboard = (event:KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); dismiss.current(); }
      if (event.key !== "Tab") return;
      const elements = Array.from(panel.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") || []);
      const first = elements[0], last = elements[elements.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    };
    document.addEventListener("keydown", keyboard);
    return () => { document.removeEventListener("keydown", keyboard); document.body.style.overflow = overflow; if(previous?.isConnected)previous.focus(); };
  }, []);
  const layers = frame.view === "layers" && product.ingredients.length > 0;
  const active = layers && frame.ingredient_index !== null && product.ingredients[frame.ingredient_index] ? frame.ingredient_index : null;
  const microphoneEnabled = microphoneState !== "off";
  const microphoneLabel = microphoneState === "starting" ? "Ativando microfone…" : microphoneState === "on" ? "Microfone ligado" : "Microfone desligado";
  const microphoneControl = live && onMicrophoneToggle ? <div className="presentation-microphone"><span role="status">{microphoneLabel}</span><button type="button" onClick={onMicrophoneToggle} aria-pressed={microphoneState === "on"} disabled={!microphoneEnabled && microphoneDisabled}>{microphoneState === "starting" ? <LoaderCircle size={18} className="spin" aria-hidden="true"/> : microphoneEnabled ? <MicOff size={18} aria-hidden="true"/> : <Mic size={18} aria-hidden="true"/>}{microphoneEnabled ? "Desligar microfone" : "Ligar microfone"}</button></div> : null;
  if(kiosk) return <div className="presentation-overlay presentation-kiosk">
    <section ref={panel} className={`product-presentation product-presentation-kiosk ${layers?"kiosk-product-layers":"kiosk-product-photo"}`} role="dialog" aria-modal="true" aria-labelledby="presentation-title" aria-describedby="presentation-narration">
      {layers?<div className="kiosk-layers-stage">
        <header className="kiosk-layers-heading"><span>Ingrediente por ingrediente</span><h2 id="presentation-title">{product.name}</h2></header>
        <IngredientList product={product} active={active}/>
        <div className="kiosk-layer-caption" id="presentation-narration" aria-live={live?"off":"polite"}>
          {active!==null?<><span>{active+1} de {product.ingredients.length}</span><strong>{product.ingredients[active]}</strong></>:<strong>Ingredientes do cardápio.</strong>}
        </div>
      </div>:<div className="kiosk-product-hero">
        <ProductImage src={product.image} alt={product.name}/>
        {product.promo_price_cents!=null?<span className="kiosk-product-offer"><Flame size={16} aria-hidden="true"/>Em oferta</span>:null}
        <h2 id="presentation-title">{product.name}</h2>
      </div>}
      <div className="kiosk-product-details">
        {!layers?<div className="kiosk-product-summary"><p id="presentation-narration">{product.description}</p><div className="kiosk-product-price">{product.promo_price_cents!=null?<del>{currency.format(product.price_cents/100)}</del>:null}<strong>{currency.format((product.promo_price_cents??product.price_cents)/100)}</strong></div></div>:null}
        <div className="kiosk-product-actions">
          <span className="kiosk-product-voice">{live?<><span className="kiosk-product-orb" aria-hidden="true"/><span>{assistantName} apresenta</span></>:<span>Explore no seu ritmo</span>}</span>
          <button ref={close} className="kiosk-product-close" onClick={onClose} aria-label={live?"Encerrar conversa e fechar apresentação":"Fechar apresentação"}><X size={20} aria-hidden="true"/><span>{live?"Encerrar conversa":"Fechar"}</span></button>
        </div>
        {microphoneControl}
        {!live?<footer className="kiosk-product-controls"><button onClick={()=>onStep(step-1)} disabled={step<=0}><ArrowLeft size={18} aria-hidden="true"/>Anterior</button><span>{step+1} / {stepCount}</span>{step<stepCount-1?<button onClick={()=>onStep(step+1)}>Próximo<ArrowRight size={18} aria-hidden="true"/></button>:<button onClick={onClose}>Concluir<Check size={18} aria-hidden="true"/></button>}</footer>:null}
      </div>
    </section>
  </div>;
  return <div className="presentation-overlay">
    <section ref={panel} className={`product-presentation ${layers?"show-layers":"show-photo"}`} role="dialog" aria-modal="true" aria-labelledby="presentation-title" aria-describedby="presentation-narration">
      <header className="presentation-heading">
        <div><span className="presentation-mode">{live?<><Volume2 size={14}/>{assistantName} apresenta</>:"Explore no seu ritmo"}</span><h2 id="presentation-title">{product.name}</h2></div>
        <div className="presentation-price">{product.promo_price_cents!=null?<del>{currency.format(product.price_cents/100)}</del>:null}<strong>{currency.format((product.promo_price_cents??product.price_cents)/100)}</strong></div>
        <button ref={close} className="presentation-close" onClick={onClose} aria-label={live?"Encerrar conversa e fechar apresentação":"Fechar apresentação"}>{live?<MicOff size={20}/>:<X size={22}/>}<span>{live?"Encerrar":"Fechar"}</span></button>
      </header>
      <div className="presentation-content">
        {layers?<IngredientList product={product} active={active}/>:<div className="presentation-photo"><ProductImage src={product.image} alt={product.name}/></div>}
        <div className="presentation-copy">
          <span className="presentation-detail-label">{layers?(active===null?"Ingredientes":`Ingrediente ${active+1} de ${product.ingredients.length}`):categoryLabel(product.category)}</span>
          {active!==null?<h3>{product.ingredients[active]}</h3>:null}
          <p id="presentation-narration" aria-live={live?"off":"polite"}>{frame.narration||product.description}</p>
          {live?<small className="presentation-voice-hint">{microphoneState === "on" ? "Pode falar para interromper ou tirar uma dúvida." : "Ligue o microfone para conversar."}</small>:<small className="presentation-voice-hint">Use as setas para explorar a apresentação.</small>}
        </div>
      </div>
      {!live?<footer className="presentation-controls"><button onClick={()=>onStep(step-1)} disabled={step<=0}><ArrowLeft size={18}/>Anterior</button><span>{step+1} / {stepCount}</span>{step<stepCount-1?<button onClick={()=>onStep(step+1)}>Próximo<ArrowRight size={18}/></button>:<button onClick={onClose}>Concluir<Check size={18}/></button>}</footer>:<div className="presentation-live-foot">{microphoneControl}</div>}
    </section>
  </div>;
}

function IngredientList({product,active}:{product:PresentationProduct;active:number|null}) {
  const list = useRef<HTMLUListElement>(null);
  useEffect(() => {
    if (active !== null) list.current?.children[active]?.scrollIntoView({block:"nearest"});
  }, [active,product.id]);
  if (product.category === "burger") {
    return <figure className="burger-layers"><BurgerLayers ingredients={product.ingredients} active={active}/><figcaption>Ilustração dos ingredientes</figcaption></figure>;
  }
  return <ul ref={list} className="presentation-ingredient-list" aria-label="Ingredientes">
    {product.ingredients.map((ingredient,index)=><li key={ingredient} aria-current={index===active?"step":undefined}>{ingredient}</li>)}
  </ul>;
}

function BurgerLayers({ingredients,active}:{ingredients:string[];active:number|null}) {
  const rows = ingredients.map(ingredient => ({ingredient,lines:ingredientLabelLines(ingredient),shape:ingredientShape(ingredient)}));
  const spacing = 46, height = rows.length * spacing + 65, breadIndex = rows.findIndex(row=>row.shape==="bread");
  return <svg className="burger-layer-svg" viewBox={`0 0 590 ${height}`} role="img" aria-label={`Ingredientes em camadas: ${ingredients.join(", ")}.${active===null?"":` Em destaque: ${ingredients[active]}.`}`}>
    <ellipse cx="151" cy={height-13} rx="124" ry="9" fill="#dfd6c6" opacity=".5"/>
    {rows.map(({ingredient,lines,shape},index)=><g key={`${ingredient}-${index}`} transform={`translate(0 ${index*spacing+14})`} className={`ingredient-layer ${active===index?"is-active":""} ${active!==null&&active!==index?"is-muted":""}`}>
      <rect className="ingredient-highlight" x="9" y="-4" width="570" height="44" rx="15"/>
      <g transform="translate(22 0)"><IngredientArt shape={shape}/></g>
      <path className="ingredient-connector" d="M265 19 H307" fill="none" strokeDasharray="3 4"/>
      <circle cx="309" cy="19" r={active===index?5:3} className="ingredient-marker"/>
      <text x="326" y={lines.length>1?13:24} className="ingredient-label">{lines.map((line,i)=><tspan x="326" dy={i?17:0} key={i}>{line}</tspan>)}</text>
    </g>)}
    {breadIndex>=0?<g className={`ingredient-layer ingredient-base ${active===breadIndex?"is-active":""} ${active!==null&&active!==breadIndex?"is-muted":""}`} transform={`translate(22 ${height-44})`}><path d="M16 7 Q129 -5 242 7 L238 18 Q128 40 20 18 Z" fill="#d99b47" stroke="#ad7132" strokeWidth="2"/><ellipse cx="129" cy="7" rx="113" ry="11" fill="#f3c779"/><path d="M42 21 Q130 34 217 21" stroke="#b67a38" strokeWidth="2" fill="none"/></g>:null}
  </svg>;
}

function Patty({veggie=false,dy=0}:{veggie?:boolean;dy?:number}) {
  return <g transform={`translate(0 ${dy})`}><path d="M17 12 Q122 -3 241 12 L239 26 Q128 44 19 26 Z" fill={veggie?"#9a7335":"#6f3d29"} stroke={veggie?"#755b2a":"#512c20"} strokeWidth="2"/><ellipse cx="129" cy="12" rx="112" ry="14" fill={veggie?"#bda057":"#975b3b"}/><path d="M46 7 L77 17 M89 4 L121 17 M133 4 L165 17 M179 6 L209 17" stroke={veggie?"#7b723b":"#683920"} strokeWidth="3" strokeLinecap="round"/>{veggie?<path d="M66 20 l6 2 m59 2 l5 -2 m65 0 l6 2" stroke="#668249" strokeWidth="4"/>:null}</g>;
}

function IngredientArt({shape}:{shape:IngredientShape}) {
  switch(shape) {
    case "bread":return <><path d="M14 29 C20 -9 234 -9 244 29 Q128 48 14 29Z" fill="#e7ae54" stroke="#ba7c32" strokeWidth="2"/><path d="M29 22 C59 2 199 1 229 22" fill="none" stroke="#f5ce82" strokeWidth="5"/><path d="M77 10 l8 3 M113 7 l7 3 M153 9 l7 -2 M184 14 l6 3 M103 20 l6 -2 M150 22 l7 2" stroke="#fff0b9" strokeWidth="3" strokeLinecap="round"/></>;
    case "beef":return <Patty/>;
    case "double-beef":return <g transform="translate(0 -1) scale(1 .75)"><Patty dy={14}/><Patty/></g>;
    case "veggie":return <Patty veggie/>;
    case "cheese":case "cheddar":return <><path d="M17 14 L133 0 L241 15 L208 34 L147 25 L83 38 L17 22Z" fill={shape==="cheddar"?"#f2a31a":"#f3ce55"} stroke="#c9952f" strokeWidth="2"/><path d="M30 15 L132 5 L225 16 L146 22 Z" fill={shape==="cheddar"?"#ffc142":"#ffe18c"}/></>;
    case "lettuce":return <><path d="M16 18 Q20 2 43 12 Q57 -3 77 10 Q98 0 118 9 Q141 -1 159 10 Q181 -1 200 12 Q226 1 242 18 Q251 35 223 30 Q206 44 186 29 Q166 43 149 29 Q127 43 106 30 Q84 43 65 29 Q38 42 33 27 Q11 34 16 18Z" fill="#82a745" stroke="#527d30" strokeWidth="2"/><path d="M35 20 Q132 8 225 21 M90 14 l-14 15 M157 13 l13 17" stroke="#b2c976" strokeWidth="2" fill="none"/></>;
    case "tomato":return <>{[71,170].map(x=><g key={x}><ellipse cx={x} cy="20" rx="60" ry="17" fill="#d95537" stroke="#aa3b2a" strokeWidth="2"/><ellipse cx={x} cy="18" rx="48" ry="12" fill="#ee7956"/><path d={`M${x-30} 18 h20 M${x+9} 18 h20 M${x} 10 v15`} stroke="#ffd297" strokeWidth="3" strokeLinecap="round"/></g>)}</>;
    case "onion":return <>{[80,157,194].map((x,i)=><g key={x} transform={`translate(0 ${i%2?5:0})`}><ellipse cx={x} cy="17" rx="51" ry="11" fill="#faf2dc" stroke="#bfa1b9" strokeWidth="3"/><ellipse cx={x} cy="17" rx="37" ry="7" fill="#fff8e9" stroke="#dfc2d4" strokeWidth="2"/></g>)}</>;
    case "caramelized-onion":return <><path d="M24 15 C57 1 83 36 111 18 S170 1 208 21 S225 21 238 12 M31 27 C56 12 100 40 130 22 S174 15 218 29" fill="none" stroke="#9b5427" strokeWidth="8" strokeLinecap="round"/><path d="M36 14 C65 6 89 28 111 17 S173 8 207 21" fill="none" stroke="#d99a43" strokeWidth="3" strokeLinecap="round"/></>;
    case "bacon":return <><path d="M18 12 L64 3 L109 15 L156 5 L200 16 L241 9 L239 25 L200 32 L154 21 L107 31 L62 19 L19 27Z" fill="#ab4d31" stroke="#793724" strokeWidth="2"/><path d="M23 17 L64 10 L109 23 L156 13 L200 25 L234 18" fill="none" stroke="#edb07c" strokeWidth="5"/></>;
    case "sauce":case "barbecue":case "herb-sauce":return <><ellipse cx="130" cy="20" rx="106" ry="13" fill={shape==="barbecue"?"#8b4026":shape==="herb-sauce"?"#a2b16d":"#e9bb79"}/><path d="M42 19 C72 5 93 32 121 17 S173 29 212 17" stroke={shape==="barbecue"?"#b96435":shape==="herb-sauce"?"#d4df9d":"#ffe5ae"} strokeWidth="7" strokeLinecap="round" fill="none"/>{shape==="herb-sauce"?<path d="M62 23 l5 -2 M113 14 l5 3 M176 21 l4 -3" stroke="#58733d" strokeWidth="3"/>:null}</>;
    default:return <ellipse cx="129" cy="20" rx="108" ry="13" fill="#c8b997" stroke="#a5987e" strokeWidth="2"/>;
  }
}

export function RemovedIngredients({ingredients}:{ingredients?:string[]}) {
  if(!ingredients?.length)return null;
  return <span className="removed-ingredients" aria-label="Ingredientes retirados">{ingredients.map(ingredient=><span key={ingredient}>Sem {ingredient}</span>)}</span>;
}
