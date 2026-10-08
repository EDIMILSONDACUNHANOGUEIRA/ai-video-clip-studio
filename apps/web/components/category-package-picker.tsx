"use client";
import {useState} from "react";
import {api} from "@/lib/api";
import type {AIOptions, CaptionFont, CaptionStyle} from "@/lib/types";
import type {OutputFormat} from "./output-controls";

export type CategoryPackage = {category:string;label:string;description:string;options:AIOptions;settings:{caption_style:CaptionStyle;font_family:CaptionFont;output_format:OutputFormat;crop_mode:"auto"|"center"|"fit"|"fit_blur"|"split";duration_preset:string;font_size:number;max_words:number}};
export function CategoryPackagePicker({value,disabled,onSelect}:{value:string;disabled:boolean;onSelect:(value:CategoryPackage|null)=>void}) {
  const [packages,setPackages]=useState<CategoryPackage[]|null>(null);
  const [error,setError]=useState(""); const [loading,setLoading]=useState(false);
  async function load() {if(packages||loading)return;setLoading(true);setError("");try{const data=await api<{packages:CategoryPackage[]}>("/v1/editor/category-packages");setPackages(data.packages);}catch(cause){setError((cause as Error).message);}finally{setLoading(false);}}
  const selected=packages?.find(item=>item.category===value);
  return <details onToggle={event=>{if(event.currentTarget.open)void load();}}><summary>Pacotes de edição por categoria</summary>
    {error&&<><p role="alert">{error}</p><button type="button" onClick={()=>void load()}>Tentar novamente</button></>}
    <label htmlFor="category-package">Pacote opcional</label><select id="category-package" value={value} disabled={disabled||!packages} onChange={event=>onSelect(packages?.find(item=>item.category===event.target.value)||null)}><option value="">Usar meus ajustes</option>{packages?.map(item=><option key={item.category} value={item.category}>{item.label}</option>)}</select>
    {selected&&<p className="muted micro">{selected.description} {selected.settings.output_format} · {selected.settings.duration_preset.replaceAll("_","–")} segundos · {selected.settings.caption_style} · {selected.settings.font_family}. Os controles abaixo têm prioridade.</p>}
  </details>;
}
