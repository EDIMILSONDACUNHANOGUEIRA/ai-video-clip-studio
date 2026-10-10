export type MomentEditingOptions = {
  punch_in:boolean;shake:boolean;flash:boolean;speed_ramp:boolean;freeze_text:boolean;
  transitions:"none"|"whip"|"glitch"|"flash_transition";slow_replay:boolean;interpolate_replay:boolean;
  hook:boolean;progress:boolean;cta:boolean;loop:boolean;keywords:boolean;reactions:boolean;
  profanity_beep:boolean;waveform:boolean;category_layout:boolean;stacked_people:boolean;
  color:"preserve"|"cinema"|"vibrant"|"vintage";hook_text:string|null;cta_text:string;
};
export const emptyMomentOptions:MomentEditingOptions={punch_in:false,shake:false,flash:false,speed_ramp:false,freeze_text:false,transitions:"none",slow_replay:false,interpolate_replay:false,hook:false,progress:false,cta:false,loop:false,keywords:false,reactions:false,profanity_beep:false,waveform:false,category_layout:false,stacked_people:false,color:"preserve",hook_text:null,cta_text:"Parte 2 no perfil"};
export type MomentRenderReport={applied:Array<{operation:number;name:string;provider:string}>;skipped:Array<{operation:number;name:string;code:string}>;time_map:{base_duration_us:number;output_duration_us:number;spans:unknown[]};interpolation:{requested:boolean;applied:boolean;code:string}};
export type MomentAnalysisReport={scope:"whole_source";coverage:Record<string,number>;warnings:string[];items:Array<{type:string;start_us:number;end_us:number;intensity:number;confidence:number;provider:string;evidence:string[]}>};
export type MomentCompilation = {
  moment_analysis?: MomentAnalysisReport;
  moment_timeline?: {items:Array<{name:string;start_us:number;end_us:number;evidence:string[]}>;warnings:string[]};
  moment_render?: MomentRenderReport;
  moment_vision?: {applied:boolean;code:string;direction?:{title?:string|null;reaction?:string|null;broll_artifact_id?:string|null}|null};
  moment_layout_report?: {applied:boolean;code?:string;mode?:string;warnings?:string[]};
  base_output_duration_us?:number;
};

export function momentCategoryOptions(category:string|null):MomentEditingOptions {
  const common={...emptyMomentOptions,hook:true,progress:true,keywords:true};
  if(category==="gameplay")return {...emptyMomentOptions,punch_in:true,shake:true,flash:true,slow_replay:true,progress:true,category_layout:true};
  if(category==="podcast"||category==="interview")return {...common,punch_in:true,waveform:true,category_layout:true};
  if(category==="vlog")return {...common,punch_in:true,reactions:true,cta:true,transitions:"whip"};
  if(category==="motivational")return {...common,punch_in:true,cta:true};
  if(category==="product"||category==="storytelling")return {...common,cta:true};
  return common;
}
