"use client";

import { memo } from "react";
import { emptyMomentOptions, momentCategoryOptions, type MomentEditingOptions } from "@/lib/moment-editing";

type Flag = {[Key in keyof MomentEditingOptions]:MomentEditingOptions[Key] extends boolean?Key:never}[keyof MomentEditingOptions];
const flags:Array<[Flag,string]>=[["punch_in","Zoom nos momentos de ênfase"],["shake","Tremida nos picos de gameplay"],["flash","Flash breve nos picos de gameplay"],["speed_ramp","Acelerar e desacelerar com áudio sincronizado"],["freeze_text","Congelamento breve com texto"],["slow_replay","Replay lento do pico de gameplay"],["interpolate_replay","Usar RIFE existente no replay quando compatível"],["hook","Gancho no topo"],["progress","Barra de progresso"],["cta","Chamada final"],["loop","Repetir abertura no final"],["keywords","Palavras-chave grandes"],["reactions","Figurinhas originais de reação"],["profanity_beep","Bipe em palavrões alinhados pelo ASR"],["waveform","Onda do áudio renderizado"],["category_layout","Composição sugerida para a categoria"],["stacked_people","Empilhar duas pessoas quando detectadas"]];

export const MomentEditingControls=memo(function MomentEditingControls({category,value,onChange,disabled=false}:{category:string|null;value:MomentEditingOptions|null|undefined;onChange:(value:MomentEditingOptions|null)=>void;disabled?:boolean}){
  const update=(next:Partial<MomentEditingOptions>)=>onChange({...value??emptyMomentOptions,...next});
  return <fieldset disabled={disabled}><legend>Momentos e efeitos por categoria</legend>
    <label className="ai-check"><input type="checkbox" checked={!!value} onChange={event=>onChange(event.target.checked?{...emptyMomentOptions}:null)}/>Ativar o catálogo de momentos nesta edição</label>
    <p className="micro muted">A energia de áudio e os cortes são medidos em todo o vídeo. Risadas, gritos e ações são hipóteses; a revisão mostra as evidências. Recursos novos começam desligados.</p>
    {value&&<><button type="button" className="button subtle" onClick={()=>onChange({...momentCategoryOptions(category),hook_text:value.hook_text,cta_text:value.cta_text,color:value.color})}>Aplicar sugestões da categoria</button>
      <p className="micro">Gameplay: zoom, flash, tremida e replay em picos; podcast/entrevista: gancho, palavras, progresso e onda sonora; vlog: reações e transições rápidas. Você decide cada item.</p>
      <div className="ai-toggles">{flags.map(([key,label])=><label key={key} className="ai-check"><input type="checkbox" checked={value[key]} disabled={(key==="interpolate_replay"&&!value.slow_replay)||(key==="stacked_people"&&!value.category_layout)} onChange={event=>update({[key]:event.target.checked,...(key==="slow_replay"&&!event.target.checked?{interpolate_replay:false}:{}),...(key==="category_layout"&&!event.target.checked?{stacked_people:false}:{})})}/>{label}</label>)}</div>
      <div className="field-grid"><label>Transição<select value={value.transitions} onChange={event=>update({transitions:event.target.value as MomentEditingOptions["transitions"]})}><option value="none">Preservar</option><option value="whip">Chicote</option><option value="glitch">Falha digital</option><option value="flash_transition">Flash</option></select></label>
      <label>Cor<select value={value.color} onChange={event=>update({color:event.target.value as MomentEditingOptions["color"]})}><option value="preserve">Preservar cor manual</option><option value="cinema">Cinema</option><option value="vibrant">Vibrante</option><option value="vintage">Vintage</option></select></label>
      <label>Gancho opcional<input value={value.hook_text??""} maxLength={80} onChange={event=>update({hook_text:event.target.value||null})}/></label>
      <label>Chamada final<input value={value.cta_text} maxLength={60} onChange={event=>update({cta_text:event.target.value})}/></label></div>
      <p className="micro muted">Replay aumenta a duração e mantém a sincronização. RIFE usa apenas pesos existentes e verificados; sem suporte, preserva quadros originais. Câmera no rosto não comprova quem está falando. A composição de gameplay conserva o quadro inteiro na parte inferior para preservar o HUD.</p></>}
  </fieldset>;
});
