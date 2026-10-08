"use client";
import type {Revision} from "@/lib/types";

export const outputFormats = ["9:16","4:5","1:1","16:9"] as const;
export type OutputFormat = typeof outputFormats[number];
export const cropModes = {auto:"Automático · seguir o rosto", center:"Centralizado",
  fit:"Vídeo completo · fundo preto", fit_blur:"Vídeo completo · fundo desfocado",
  split:"Dividido · rosto em cima e tela embaixo"} as const;

export function OutputControls({format,mode,onFormat,onMode,idPrefix="output",disabled=false}:{
  format:OutputFormat;mode:Revision["crop_mode"];onFormat:(value:OutputFormat)=>void;
  onMode:(value:Revision["crop_mode"])=>void;idPrefix?:string;disabled?:boolean;
}) {
  return <div className="field-grid">
    <div><label htmlFor={idPrefix+"-format"}>Formato de saída</label>
      <select id={idPrefix+"-format"} value={format} disabled={disabled} onChange={event=>onFormat(event.target.value as OutputFormat)}>
        {outputFormats.map(value=><option value={value} key={value}>{value}{value==="9:16" ? " · vertical" : value==="16:9" ? " · horizontal" : value==="1:1" ? " · quadrado" : " · retrato"}</option>)}
      </select></div>
    <div><label htmlFor={idPrefix+"-crop"}>Modo de enquadramento</label>
      <select id={idPrefix+"-crop"} value={mode} disabled={disabled} onChange={event=>onMode(event.target.value as Revision["crop_mode"])}>
        {Object.entries(cropModes).map(([value,label])=><option value={value} key={value}>{label}</option>)}
      </select></div>
    {mode==="split" && <p className="muted micro">O painel superior recorta a região do rosto; o inferior mostra a fonte inteira. A webcam e a tela precisam estar no mesmo vídeo de origem.</p>}
  </div>;
}
