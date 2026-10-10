import type { AdvancedEditingOptions, Caption, Clip, ColorPreset, EditorControls, EditorLocks, Revision, SmartCaptionOptions } from "./types";

export const audioDefaults = { music_asset_id: null, music_volume: 0.15, music_offset_us: 0, music_ducking: true, remove_silence: false, silence_min_us: 700_000, silence_padding_us: 150_000 } as const;
export function normalizeRevision(document: Revision): Revision {
  const result = { ...audioDefaults, ...structuredClone(document) };
  if (result.advanced == null) delete result.advanced;
  if (result.editor == null) delete result.editor;
  return result;
}
export function normalizeClip(clip: Clip): Clip { return { ...clip, document: normalizeRevision(clip.document) }; }

export function validateRevision(document: Revision, sourceDuration: number): string | null {
  const bounded = (value: number, minimum: number, maximum: number) => Number.isFinite(value) && value >= minimum && value <= maximum;
  if (document.font_family != null && !["DejaVu Sans","Poppins","Poppins Black","Anton","Bebas Neue"].includes(document.font_family)) return "Selecione uma fonte empacotada.";
  if (document.output_format != null && !["9:16","4:5","1:1","16:9"].includes(document.output_format)) return "Selecione um formato de saída válido.";
  if (!["auto","center","fit","fit_blur","split"].includes(document.crop_mode)) return "Selecione um enquadramento válido.";
  if (!Number.isSafeInteger(document.start_us) || !Number.isSafeInteger(document.end_us)
      || document.start_us < 0 || document.end_us > sourceDuration || document.end_us <= document.start_us
      || document.end_us - document.start_us > 120_000_000) return "Informe um trecho de até 120 s dentro do vídeo original.";
  if (!bounded(document.zoom, 1, 2) || !bounded(document.volume, 0, 2)) return "Zoom e volume estão fora dos limites.";
  if (document.music_asset_id !== null && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(document.music_asset_id)) return "Selecione uma música válida da biblioteca deste projeto.";
  if (!bounded(document.music_volume, 0, 1)) return "O volume da música deve estar entre 0% e 100%.";
  if (!Number.isSafeInteger(document.music_offset_us) || !bounded(document.music_offset_us, 0, 599_999_999)) return "O início na música deve estar entre 0 e 599.999999 segundos.";
  if (typeof document.music_ducking !== "boolean" || typeof document.remove_silence !== "boolean") return "Revise as opções de música e pausas.";
  if (!Number.isSafeInteger(document.silence_min_us) || !bounded(document.silence_min_us, 300_000, 5_000_000)) return "A pausa mínima deve estar entre 0.3 e 5 segundos.";
  if (!Number.isSafeInteger(document.silence_padding_us) || !bounded(document.silence_padding_us, 50_000, 500_000)) return "A margem em cada extremidade deve estar entre 0.05 e 0.5 segundo.";
  if (!Number.isInteger(document.font_size) || !bounded(document.font_size, 28, 100)
      || !Number.isInteger(document.max_words) || !bounded(document.max_words, 1, 12)) return "Revise tamanho da fonte e palavras por legenda.";
  if (![document.caption_x, document.caption_y].every(value => bounded(value, 0.1, 0.9))
      || ![document.crop_x, document.crop_y].every(value => value === null || bounded(value, 0, 1))) return "A posição deve estar dentro da imagem.";
  let previousStart = -1;
  for (const caption of document.captions || []) {
    if (!Number.isSafeInteger(caption.start_us) || !Number.isSafeInteger(caption.end_us)
      || caption.start_us < document.start_us || caption.start_us < previousStart || caption.end_us > document.end_us || caption.end_us <= caption.start_us
      || typeof caption.text !== "string" || caption.text.length > 500) return "Os tempos das legendas devem estar dentro do trecho selecionado.";
    previousStart = caption.start_us;
  }
  return validateAdvancedOptions(document.advanced) || validateEditorControls(document.editor, document.start_us, document.end_us);
}

export const advancedDefaults: AdvancedEditingOptions = {voice_enhancement:false,speaker_analysis:false,color:null,quality_review:false,thumbnails:false,object_tracking:false,segment_subject:false,subject_region:null,upscale:false,interpolate:false,thumbnail_presets:false,thumbnail_text:null};
export const colorPresets: Record<ColorPreset,string> = {neutral:"Neutro",clean:"Clean",natural:"Natural",cinematic_soft:"Cinematic Soft",warm:"Quente",cold:"Frio",cool:"Frio suave",cinematic:"Cinemático",product:"Produto",podcast:"Podcast",vlog:"Vlog",vibrant:"Vibrante",vintage:"Vintage"};
const plainText = (value: unknown, minimum: number, maximum: number) => typeof value === "string" && value.length >= minimum && value.length <= maximum && !/[\u0000-\u001f{}<>\\]/.test(value);
export function validateAdvancedOptions(value: Revision["advanced"]): string | null {
  if (value == null) return null;
  const bounded = (number: unknown, minimum: number, maximum: number): number is number => typeof number === "number" && Number.isFinite(number) && number >= minimum && number <= maximum;
  if (typeof value !== "object" || Object.keys(value).some(key => !Object.keys(advancedDefaults).includes(key))) return "Revise os campos dos recursos profissionais.";
  for (const key of ["voice_enhancement","speaker_analysis","quality_review","thumbnails","object_tracking","segment_subject","upscale","interpolate"] as const) {
    if (typeof value[key] !== "boolean") return "Revise as opções dos recursos profissionais.";
  }
  if (value.color != null) {
    const color=value.color;
    if (Object.keys(color).some(key => !["version","input_space","output_space","preset","exposure_stops","saturation"].includes(key)) || color.version !== "studio-color-v1" || color.input_space !== "rec709_display" || color.output_space !== "rec709_display" || !Object.hasOwn(colorPresets, color.preset) || !bounded(color.exposure_stops,-1,1) || !bounded(color.saturation,0.5,1.5)) return "Revise o perfil de cor, exposição e saturação.";
  }
  const region=value.subject_region;
  if (value.segment_subject !== (region != null)) return "Selecione uma região para segmentar o elemento.";
  if (value.thumbnail_presets !== undefined && typeof value.thumbnail_presets !== "boolean") return "Revise as opções de miniaturas.";
  const overlay = value.thumbnail_text;
  if (overlay != null && (typeof overlay !== "object" || Object.keys(overlay).some(key => !["title","cta"].includes(key)) || !plainText(overlay.title, 3, 40) || (overlay.cta != null && !plainText(overlay.cta, 1, 24)))) return "O texto da miniatura deve ter de 3 a 40 caracteres, e o CTA até 24, sem marcação.";
  if ((value.thumbnail_presets || overlay != null) && !value.thumbnails) return "Ative as miniaturas para gerar capas por plataforma.";
  if (region != null && (Object.keys(region).some(key => !["x","y","width","height"].includes(key)) || !bounded(region.x,0,1) || !bounded(region.y,0,1) || !bounded(region.width,Number.MIN_VALUE,1) || !bounded(region.height,Number.MIN_VALUE,1) || region.x + region.width > 1 || region.y + region.height > 1)) return "A região de segmentação precisa ficar dentro da imagem.";
  return null;
}
export const smartCaptionDefaults: SmartCaptionOptions = {version:"smart-captions-v1",max_lines:2,punctuation_breaks:true,keyword_emphasis:false,emoji:false,speaker_aware:false,dynamic_position:false};
export const lockDefaults: EditorLocks = {scenes:[],audio:false,captions:false,crop:false,broll:false};
export const editorDefaults: EditorControls = {version:"editor-controls-v1",smart_captions:null,locks:null,brand_kit:false};
/** Mirrors backend EditorControls: unknown fields, unordered or out-of-range locks are refused before saving. */
export function validateEditorControls(value: Revision["editor"], start: number, end: number): string | null {
  if (value == null) return null;
  const only = (item: object, keys: string[]) => Object.keys(item).every(key => keys.includes(key));
  if (typeof value !== "object" || !only(value, Object.keys(editorDefaults)) || value.version !== "editor-controls-v1" || typeof value.brand_kit !== "boolean") return "Revise os controles do editor.";
  const smart = value.smart_captions;
  if (smart != null && (!only(smart, Object.keys(smartCaptionDefaults)) || smart.version !== "smart-captions-v1" || ![1,2].includes(smart.max_lines)
      || (["punctuation_breaks","keyword_emphasis","emoji","speaker_aware","dynamic_position"] as const).some(key => typeof smart[key] !== "boolean"))) return "Revise as opções de legendas inteligentes.";
  const locks = value.locks;
  if (locks == null) return null;
  if (!only(locks, Object.keys(lockDefaults)) || (["audio","captions","crop","broll"] as const).some(key => typeof locks[key] !== "boolean") || !Array.isArray(locks.scenes) || locks.scenes.length > 32) return "Revise os bloqueios.";
  let previousEnd = -1;
  for (const scene of locks.scenes) {
    if (!scene || !only(scene, ["start_us","end_us"]) || !Number.isSafeInteger(scene.start_us) || !Number.isSafeInteger(scene.end_us)
        || scene.start_us < start || scene.end_us > end || scene.end_us <= scene.start_us || scene.start_us < previousEnd) return "Cenas bloqueadas devem estar dentro do trecho, em ordem e sem sobreposição.";
    previousEnd = scene.end_us;
  }
  return null;
}
export function trimCaptions(captions: Caption[] | null, start: number, end: number): Caption[] | null {
  if (captions === null) return null;
  // Drop partially cut captions instead of inventing precise word timestamps.
  return captions.filter(item => item.start_us >= start && item.end_us <= end).map(item => ({ ...item }));
}
export function revisionPayload(clip: Clip, document: Revision, expectedRevision = clip.revision) {
  return { ...normalizeRevision(document), expected_revision: expectedRevision };
}
