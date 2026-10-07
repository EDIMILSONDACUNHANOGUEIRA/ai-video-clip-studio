import type { AIOptions, AIReport, Clip, CreativeEffect } from "./types";

export const defaultAIOptions: AIOptions = {category: null, intensity: "professional", captions: true, caption_emphasis: true, zoom: true, remove_pauses: false, transitions: false, sound_effects: false};
export const categories: Record<string, string> = {podcast: "Podcast", gameplay: "Gameplay", educational: "Educacional", storytelling: "História", motivational: "Motivacional", vlog: "Vlog", interview: "Entrevista", technology: "Tecnologia", news: "Notícias", tutorial: "Tutorial", product: "Produto"};
export const decisionLabels: Record<string, string> = {caption: "Legendas", caption_emphasis: "Destaque de palavra", zoom: "Zoom", pause_removal: "Remover pausa", transition: "Transição", sound_effect: "Efeito sonoro", creative_preset: "Preset criativo suave", visual_asset: "Recurso visual próprio"};
export function aiPayload(clip: Clip, options: AIOptions, report: AIReport | null, disabled: number[], visualAssets: Array<{artifact_id: string; start_us: number; end_us: number}>, sounds: string[], creative: CreativeEffect[] = []) {
  return {expected_revision: clip.revision, options: report?.options ?? options,
    source_plan_id: report ? clip.ai_edit?.plan_artifact_id : null,
    disabled_decisions: report ? disabled : [], visual_assets: visualAssets, sound_asset_ids: sounds, creative_effects: creative};
}
