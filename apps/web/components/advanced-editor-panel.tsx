"use client";

import { memo, useEffect, useState } from "react";
import { api, contentUrl, seconds } from "@/lib/api";
import { advancedDefaults, colorPresets } from "@/lib/revisions";
import type { AdvancedEditingOptions, Artifact, ColorProfile, ProfessionalRuntime, Revision } from "@/lib/types";

type Props = {value:Revision["advanced"];onChange:(value:Revision["advanced"])=>void;disabled:boolean;artifact?:Artifact;clipId:string;renderedRevision?:number};
const neutralColor:ColorProfile={version:"studio-color-v1",input_space:"rec709_display",output_space:"rec709_display",preset:"neutral",exposure_stops:0,saturation:1};
const featureLabels:Array<[keyof Pick<AdvancedEditingOptions,"voice_enhancement"|"speaker_analysis"|"quality_review"|"thumbnails"|"object_tracking"|"segment_subject"|"upscale"|"interpolate">,keyof ProfessionalRuntime["features"],string]>=[
  ["voice_enhancement","voice_enhancement","Melhorar voz com DeepFilterNet"],
  ["speaker_analysis","speaker_analysis","Analisar turnos de falantes"],
  ["quality_review","quality_review","Conferir qualidade técnica do export"],
  ["thumbnails","thumbnails","Gerar miniaturas de frames reais"],
  ["object_tracking","object_tracking","Analisar rastreamento de elementos"],
  ["segment_subject","segmentation","Segmentar uma região selecionada"],
  ["upscale","upscale","Testar restauração de um frame com Real-ESRGAN"],
  ["interpolate","interpolate","Testar interpolação em prévia curta a 60 fps"],
];

function localArtifactLink(url:unknown):string|null {
  if (typeof url !== "string") return null;
  try {return contentUrl(url);} catch {return null;}
}

export const AdvancedEditorPanel=memo(function AdvancedEditorPanel({value,onChange,disabled,artifact,clipId,renderedRevision}:Props){
  const [open,setOpen]=useState(false), [runtime,setRuntime]=useState<ProfessionalRuntime|null>(null), [loading,setLoading]=useState(false), [error,setError]=useState("");
  const current={...advancedDefaults,...value};
  useEffect(()=>{
    if (!open) return;
    const controller=new AbortController();setRuntime(null);setLoading(true);setError("");
    void api<ProfessionalRuntime>("/v1/advanced/runtime",{signal:controller.signal}).then(result=>{
      if (controller.signal.aborted) return;
      if (result.version!=="professional-runtime-v1" || result.scope!=="configuration_only" || !result.features) throw new Error("Não foi possível conferir os recursos profissionais.");
      setRuntime(result);
    }).catch(cause=>{if (!controller.signal.aborted) {setError((cause as Error).message);setRuntime(null);}}).finally(()=>{if (!controller.signal.aborted) setLoading(false);});
    return()=>controller.abort();
  },[open]);
  function update(change:Partial<AdvancedEditingOptions>){
    const next={...current,...change};
    if (!next.thumbnails) {next.thumbnail_presets=false;next.thumbnail_text=null;}
    const enabled=next.color!==null||featureLabels.some(([key])=>next[key]);
    onChange(enabled?next:undefined);
  }
  function configured(feature:keyof ProfessionalRuntime["features"]){return runtime?.features[feature]?.configured===true;}
  const metadata=artifact?.metadata;
  const thumbnails=metadata?.thumbnails?.artifacts ?? metadata?.thumbnails?.candidates ?? [];
  const derived=metadata?.advanced_video?.artifacts ?? metadata?.advanced_video?.derived ?? [];
  const quality=metadata?.professional_quality;
  const presets=metadata?.thumbnails?.presets?.files ?? [];
  const brandedUrl=localArtifactLink(metadata?.brand?.branded_export?.content_url);
  const timeline=Number.isSafeInteger(renderedRevision) && renderedRevision!>0 && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(clipId)?`/api/backend/v1/clips/${clipId}/timeline.otio?revision=${renderedRevision}`:null;
  return <section className="ai-panel" aria-label="Recursos profissionais">
    <button type="button" className="button subtle" aria-expanded={open} onClick={()=>setOpen(p=>!p)}>{open?"Recolher recursos profissionais":"Recursos profissionais"}</button>
    {open&&<div>
      <p className="muted micro">Escolha os recursos desta revisão, salve e renderize. A disponibilidade abaixo informa a configuração local; o relatório do export mostra o que foi realmente aplicado.</p>
      {loading&&<p role="status" className="micro">Conferindo recursos locais…</p>}
      {error&&<p role="alert" className="notice error">{error}</p>}
      <fieldset disabled={disabled}><legend>Processamento opcional</legend>
        {featureLabels.map(([key,feature,label])=><div key={key}><label className="checkbox-row"><input type="checkbox" checked={current[key]} disabled={!configured(feature)&&!current[key]} onChange={event=>update({[key]:event.target.checked,...(key==="segment_subject"?{subject_region:event.target.checked?{x:0.2,y:0.1,width:0.6,height:0.8}:null}:{})})}/>{label}</label>
          {!configured(feature)&&!loading&&<p className="muted micro">{feature==="speaker_analysis"?"A análise de falantes requer pesos locais autorizados. Ela não identifica pessoas nem associa automaticamente rosto e voz.":"Recurso indisponível na configuração local atual."}</p>}
        </div>)}
        {current.thumbnails&&<div><label className="checkbox-row"><input type="checkbox" checked={!!current.thumbnail_presets} onChange={event=>update({thumbnail_presets:event.target.checked,thumbnail_text:event.target.checked?current.thumbnail_text??null:null})}/>Gerar capas para YouTube, Shorts, Reels e TikTok</label>
          {current.thumbnail_presets&&<div className="field-grid"><label>Título da capa (opcional)<input maxLength={40} value={current.thumbnail_text?.title??""} placeholder="Sem texto" onChange={event=>update({thumbnail_text:event.target.value?{title:event.target.value,cta:current.thumbnail_text?.cta??null}:null})}/></label><label>Chamada curta (opcional)<input maxLength={24} value={current.thumbnail_text?.cta??""} disabled={!current.thumbnail_text} onChange={event=>update({thumbnail_text:{title:current.thumbnail_text!.title,cta:event.target.value||null}})}/></label><p className="muted micro">Use um texto fiel ao conteúdo do vídeo. A capa usa o melhor frame real; nada é gerado artificialmente.</p></div>}</div>}
        <p className="muted micro">SAM2 gera a máscara e a sobreposição de um frame. Real-ESRGAN gera uma imagem de teste com até 1.024 pixels. RIFE gera uma prévia de até meio segundo, com até 256 pixels, a 60 fps. Revise esses resultados antes de usar. O MP4 principal mantém o formato de 30 fps.</p>
        {current.segment_subject&&<div><p className="micro">Região inicial no export (coordenadas de 0 a 1). Revise a máscara gerada antes de utilizar a cópia.</p><div className="field-grid">{(["x","y","width","height"] as const).map((key,index)=><label key={key}>{["Região: posição horizontal","Região: posição vertical","Região: largura","Região: altura"][index]}<input type="number" min={index<2?0:0.01} max="1" step="0.01" value={current.subject_region?.[key]??0} onChange={event=>update({subject_region:{...(current.subject_region??{x:0.2,y:0.1,width:0.6,height:0.8}),[key]:Number(event.target.value)}})}/></label>)}</div></div>}
        <label className="checkbox-row"><input type="checkbox" checked={current.color!==null} disabled={!configured("color")&&current.color===null} onChange={event=>update({color:event.target.checked?{...neutralColor}:null})}/>Aplicar perfil de cor com OpenColorIO</label>
        {current.color&&<div className="field-grid"><label>Perfil de cor<select value={current.color.preset} onChange={event=>update({color:{...current.color!,preset:event.target.value as ColorProfile["preset"]}})}>{Object.entries(colorPresets).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label><label>Exposição (stops)<input type="number" min="-1" max="1" step="0.1" value={current.color.exposure_stops} onChange={event=>update({color:{...current.color!,exposure_stops:Number(event.target.value)}})}/></label><label>Saturação<input type="number" min="0.5" max="1.5" step="0.05" value={current.color.saturation} onChange={event=>update({color:{...current.color!,saturation:Number(event.target.value)}})}/></label><p className="muted micro">Perfil Rec.709 de exibição. O preview atual mostra o MP4 salvo; alterações de cor aparecem após a renderização.</p></div>}
      </fieldset>
      {quality&&<div><h4>Qualidade da revisão exportada</h4><p className="micro">{quality.status==="PASS"?"Verificações disponíveis aprovadas":quality.status==="WARNING"?"Export com avisos para revisar":"Falha na verificação técnica"} · {quality.measurements.sampled_frames} frames · {quality.measurements.pcm_sample_count} amostras PCM · {quality.measurements.caption_cues} legendas.</p>{quality.checks.filter(item=>item.status!=="PASS").map(check=><p key={check.code} className="notice micro">{check.message}</p>)}{quality.recommendations.map((recommendation,index)=><p className="micro" key={index}>{recommendation}</p>)}<p className="muted micro">A checagem usa amostras e não avalia a qualidade estética nem confirma a sincronia semântica.</p></div>}
      {metadata?.voice_enhancement&&<p className="micro">Voz: {metadata.voice_enhancement.applied?"DeepFilterNet aplicado":"processamento adicional não aplicado; áudio preservado"}.</p>}
      {metadata?.color&&<p className="micro">Cor do export: {metadata.color.profile?.preset??"perfil registrado"} · {metadata.color.provider??"processador local"}.</p>}
      {thumbnails.length>0&&<div><h4>Miniaturas do vídeo real</h4><div className="field-grid">{thumbnails.map(candidate=>{const url=localArtifactLink(candidate.content_url);return url?<figure key={candidate.id}><img src={url} alt={`Frame real aos ${seconds(candidate.output_time_us)} segundos`} loading="lazy" style={{width:"100%",maxHeight:180,objectFit:"contain"}}/><figcaption className="micro">{seconds(candidate.output_time_us)} s{candidate.selected?" · sugerida":""} · <a href={url} download>Baixar miniatura</a></figcaption></figure>:null;})}</div><p className="muted micro">Sugestões por exposição, contraste e bordas. O ranking não mede atratividade ou chance de clique.</p></div>}
      {presets.length>0&&<div><h4>Capas por plataforma</h4>{presets.map(item=>{const url=localArtifactLink(item.content_url);return url?<p key={item.id} className="micro"><a href={url} download>Baixar capa {item.format}{item.width&&item.height?` · ${item.width}×${item.height}`:""}</a></p>:null;})}</div>}
      {brandedUrl&&<p><a className="button subtle" href={brandedUrl} download>Baixar versão com intro/outro da marca</a></p>}
      {derived.length>0&&<div><h4>Cópias derivadas</h4>{derived.map(item=>{const url=localArtifactLink(item.content_url);return url?<p key={item.id}><a className="button subtle" href={url} download>Baixar cópia: {item.tool??item.kind??"processamento opcional"}{item.frame_rate||item.fps?` · ${item.frame_rate??item.fps} fps`:""}</a></p>:null;})}</div>}
      {timeline&&<a className="button subtle" href={timeline} download>Baixar timeline OTIO v{renderedRevision}</a>}
    </div>}
  </section>;
});
