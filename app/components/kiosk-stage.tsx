"use client";

import { useEffect, useState, type ReactNode } from "react";
import { LoaderCircle, Maximize2, MessageCircle, Mic, MicOff, Minimize2, RotateCcw, ShoppingBag, Sparkles, UtensilsCrossed } from "lucide-react";
import { tableLabel } from "@/lib/mesa/menu";
import type { MicrophoneState } from "@/lib/mesa/voice";
import "./kiosk-stage.css";

export type KioskStageProps = {
  assistantName: string;
  restaurantName: string;
  hardwareAvailable: boolean;
  table: string;
  voiceState: string;
  voiceClosing: boolean;
  microphoneState: MicrophoneState;
  busy: boolean;
  ready: boolean;
  voiceConfigured: boolean;
  itemCount: number;
  onVoiceToggle: () => void;
  onMenu: () => void;
  onCart: () => void;
  onText: () => void;
  onNewSession: () => void;
  warning?: boolean;
  onContinue?: () => void;
  children?: ReactNode;
};

const stateLabels: Record<string, string> = {
  idle: "Pronta para conversar",
  connecting: "Conectando a conversa…",
  listening: "Estou ouvindo você",
  thinking: "Só um instante…",
  speaking: "Falando com você",
  closing: "Finalizando nossa conversa",
};

export function KioskStage({
  assistantName, restaurantName, hardwareAvailable, table, voiceState, voiceClosing, microphoneState, busy, ready, voiceConfigured,
  itemCount, onVoiceToggle, onMenu, onCart, onText, onNewSession,
  warning = false, onContinue, children,
}: KioskStageProps) {
  const [fullscreen, setFullscreen] = useState(false);
  const [fullscreenError, setFullscreenError] = useState("");
  const voiceActive = voiceState !== "idle" || voiceClosing;
  const state = voiceClosing ? "closing" : busy && !voiceActive ? "thinking" : voiceState === "listening" && microphoneState === "off" ? "idle" : voiceState;
  const status = !ready && !voiceActive ? "Preparando sua mesa…" : stateLabels[state] || stateLabels.idle;
  const microphoneLabel = microphoneState === "starting" ? "Ativando microfone…" : microphoneState === "on" ? "Microfone ligado" : "Microfone desligado";
  const microphoneEnabled = microphoneState !== "off";
  const heading = busy ? "Só um instante." : voiceConfigured ? "Pode falar. Estou por aqui." : "Como podemos ajudar?";

  useEffect(() => {
    const updateFullscreen = () => setFullscreen(Boolean(document.fullscreenElement));
    updateFullscreen();
    document.addEventListener("fullscreenchange", updateFullscreen);
    return () => document.removeEventListener("fullscreenchange", updateFullscreen);
  }, []);

  async function toggleFullscreen() {
    setFullscreenError("");
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else if (document.documentElement.requestFullscreen) {
        await document.documentElement.requestFullscreen();
      } else {
        setFullscreenError("Use a tecla F11 do navegador para abrir em tela inteira.");
      }
    } catch {
      setFullscreenError("O navegador não abriu a tela inteira. Você também pode usar a tecla F11.");
    }
  }

  return (
    <section className="kiosk-stage" data-voice-state={state} aria-label={`Atendimento com ${assistantName}`}>
      <header className="kiosk-stage-header">
        <div className="kiosk-stage-identity"><Sparkles size={18} aria-hidden="true"/><span>{assistantName}<small>{restaurantName}</small></span></div>
        <div className="kiosk-stage-header-actions">
          <span className="kiosk-stage-table"><strong>{tableLabel(table)}</strong></span>
          <button type="button" className="kiosk-stage-fullscreen" onClick={toggleFullscreen} aria-label={fullscreen ? "Sair da tela inteira" : "Abrir em tela inteira"} title={fullscreen ? "Sair da tela inteira" : "Tela inteira"}>
            {fullscreen ? <Minimize2 size={18} aria-hidden="true"/> : <Maximize2 size={18} aria-hidden="true"/>}
            <span>{fullscreen ? "Sair da tela inteira" : "Tela inteira"}</span>
          </button>
        </div>
      </header>

      <div className="kiosk-stage-center">
        <div className="kiosk-stage-orbit" aria-hidden="true">
          <span className="kiosk-stage-ring kiosk-stage-ring-outer"/>
          <span className="kiosk-stage-ring kiosk-stage-ring-inner"/>
          <div className="kiosk-stage-orb"><div className="kiosk-stage-wave"><i/><i/><i/><i/><i/></div></div>
        </div>
        <div className="kiosk-stage-copy">
          <p className="kiosk-stage-status" role="status"><span aria-hidden="true"/>{voiceActive && voiceState !== "listening" ? `${status} · ` : ""}{microphoneLabel}</p>
          {!voiceActive ? <h1>{heading}</h1> : null}
          {!voiceActive ? <p className="kiosk-stage-invitation">{!voiceConfigured ? "Toque abaixo para conversar por texto." : hardwareAvailable ? "Toque abaixo ou use o botão do totem." : "Toque abaixo para ligar o microfone."}</p> : null}
        </div>
        <button
          type="button"
          className={`kiosk-stage-voice${microphoneEnabled ? " is-active" : ""}`}
          disabled={!microphoneEnabled && (!ready || busy || voiceClosing)}
          aria-pressed={voiceConfigured ? microphoneState === "on" : undefined}
          onClick={voiceActive || voiceConfigured ? onVoiceToggle : onText}
        >
          {microphoneState === "starting" ? <LoaderCircle size={19} className="spin" aria-hidden="true"/> : microphoneEnabled ? <MicOff size={19} aria-hidden="true"/> : voiceConfigured ? <Mic size={20} aria-hidden="true"/> : <MessageCircle size={20} aria-hidden="true"/>}
          {microphoneEnabled ? "Desligar microfone" : voiceConfigured ? "Ligar microfone" : "Conversar por texto"}
        </button>
        {warning && onContinue ? <div className="kiosk-stage-warning" role="status"><span>Quer continuar por aqui?</span><button type="button" onClick={onContinue}>Continuar conversa</button></div> : null}
        {fullscreenError ? <p className="kiosk-stage-feedback" role="status">{fullscreenError}</p> : null}
        {children}
      </div>

      <nav className="kiosk-stage-tools" aria-label="Opções do atendimento">
        <button type="button" onClick={onMenu}><UtensilsCrossed size={18} aria-hidden="true"/><span>Cardápio</span></button>
        <button type="button" onClick={onCart}><ShoppingBag size={18} aria-hidden="true"/><span>Seu pedido</span>{itemCount > 0 ? <span className="kiosk-stage-count" aria-label={`${itemCount} ${itemCount === 1 ? "item" : "itens"}`}>{itemCount}</span> : null}</button>
        <button type="button" onClick={onText}><MessageCircle size={18} aria-hidden="true"/><span>Escrever</span></button>
        <button type="button" onClick={onNewSession} disabled={busy || voiceClosing}><RotateCcw size={17} aria-hidden="true"/><span>Novo atendimento</span></button>
      </nav>
    </section>
  );
}
