"""Generative providers: what each needs from ComfyUI (core nodes, model files) and its licence.

Licence notes are the operator's starting point, not legal advice; each provider stays disabled
until the operator lists it in STUDIO_GENERATIVE_PROVIDERS after reading the licence.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ModelFile:
    folder: str  # ComfyUI models/<folder>
    name: str


@dataclass(frozen=True)
class Provider:
    id: str
    role: str  # GenerativeVideoProvider | GenerativeEditProvider | MotionProvider
    capability: str  # image_to_video | reference_to_video | motion_transfer
    title: str
    nodes: tuple[str, ...]
    models: tuple[ModelFile, ...]
    license: str
    license_url: str
    commercial_use: str  # allowed | conditional | restricted
    license_notes: str
    min_vram_gb: int
    custom_nodes: tuple[str, ...] = field(default_factory=tuple)  # not installed by the Studio
    workflow: str | None = None  # builder in workers.generative.workflows; None = not runnable


WAN_TEXT = ModelFile("text_encoders", "umt5_xxl_fp8_e4m3fn_scaled.safetensors")

PROVIDERS = {
    provider.id: provider
    for provider in (
        Provider(
            id="wan22_ti2v_5b", role="GenerativeVideoProvider", capability="image_to_video",
            title="Wan 2.2 TI2V 5B (imagem → vídeo)",
            nodes=("UNETLoader", "CLIPLoader", "VAELoader", "LoadImage", "CLIPTextEncode", "Wan22ImageToVideoLatent",
                   "ModelSamplingSD3", "KSampler", "VAEDecode", "CreateVideo", "SaveVideo"),
            models=(ModelFile("diffusion_models", "wan2.2_ti2v_5B_fp16.safetensors"), WAN_TEXT,
                    ModelFile("vae", "wan2.2_vae.safetensors")),
            license="Apache-2.0", license_url="https://github.com/Wan-Video/Wan2.2",
            commercial_use="allowed", license_notes="Pesos e código Apache-2.0; o conteúdo gerado segue as regras de uso do modelo.",
            min_vram_gb=8, workflow="wan22_ti2v",
        ),
        Provider(
            id="wan21_vace_1_3b", role="GenerativeEditProvider", capability="reference_to_video",
            title="Wan 2.1 VACE 1.3B (referência → vídeo)",
            nodes=("UNETLoader", "CLIPLoader", "VAELoader", "LoadImage", "CLIPTextEncode", "WanVaceToVideo",
                   "KSampler", "TrimVideoLatent", "VAEDecode", "CreateVideo", "SaveVideo"),
            models=(ModelFile("diffusion_models", "wan2.1_vace_1.3B_fp16.safetensors"), WAN_TEXT,
                    ModelFile("vae", "wan_2.1_vae.safetensors")),
            license="Apache-2.0", license_url="https://github.com/ali-vilab/VACE",
            commercial_use="allowed", license_notes="Wan 2.1 VACE é Apache-2.0.",
            min_vram_gb=8, workflow="wan_vace_reference",
        ),
        Provider(
            id="ltxv_i2v", role="GenerativeVideoProvider", capability="image_to_video",
            title="LTX-Video (imagem → vídeo)",
            nodes=("CheckpointLoaderSimple", "CLIPLoader", "LoadImage", "CLIPTextEncode", "LTXVImgToVideo",
                   "LTXVConditioning", "KSampler", "VAEDecode", "CreateVideo", "SaveVideo"),
            models=(ModelFile("checkpoints", "ltx-video-2b-v0.9.5.safetensors"),
                    ModelFile("text_encoders", "t5xxl_fp16.safetensors")),
            license="LTX-Video (licença própria da Lightricks)", license_url="https://huggingface.co/Lightricks/LTX-Video",
            commercial_use="conditional",
            license_notes="Licença própria da Lightricks; para o LTX-2 o uso comercial é gratuito só abaixo do limite de receita anual definido por ela. Ler os termos da versão usada.",
            min_vram_gb=12, workflow="ltxv_i2v",
        ),
        Provider(
            id="framepack_i2v", role="GenerativeVideoProvider", capability="image_to_video",
            title="FramePack (HunyuanVideo, imagem → vídeo)",
            nodes=(), models=(),
            license="Tencent Hunyuan Community License (pesos); código FramePack Apache-2.0", license_url="https://github.com/lllyasviel/FramePack",
            commercial_use="restricted",
            license_notes="Não vale na União Europeia, no Reino Unido e na Coreia do Sul; distribuição exige o aviso da Tencent.",
            min_vram_gb=6, custom_nodes=("ComfyUI-FramePackWrapper",),
        ),
        Provider(
            id="wan_move", role="MotionProvider", capability="motion_transfer",
            title="Wan-Move (controle de movimento por pontos)",
            nodes=(), models=(),
            license="a confirmar no repositório do Wan-Move (base Wan 2.1, Apache-2.0)", license_url="https://github.com/ali-vilab/Wan-Move",
            commercial_use="conditional", license_notes="Requer o pacote de nós ComfyUI-WanVideoWrapper (não instalado pelo Studio) e o modelo Wan2.1-I2V-14B; licença dos pesos a confirmar.",
            min_vram_gb=16, custom_nodes=("ComfyUI-WanVideoWrapper",),
        ),
    )
}
