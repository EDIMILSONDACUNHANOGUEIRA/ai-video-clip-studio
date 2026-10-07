"""Every model the Studio can use: where it lives under the models root, its pinned identity
(size and SHA-256), its official source, licence and resource needs.

The ModelManager installs only what is listed here, only from these sources and only after the
operator confirms. Identities are the same ones the runtimes and the launcher already verify
(``workers.transcription.model``, ``scripts/prepare_visual_models.py``,
``scripts/professional_runtime.py`` and ``workers.generative.catalog``); a unit test keeps them
equal. VRAM/RAM figures are planning estimates, not measurements.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path, PurePosixPath

from workers.generative.catalog import PROVIDERS
from workers.transcription.model import LICENSE_URL as WHISPER_LICENSE_URL
from workers.transcription.model import MODEL_BASE_URL as WHISPER_BASE_URL
from workers.transcription.model import PINNED_FILES as WHISPER_FILES

VERSION = "model-catalog-v1"
# Top-level folders of the models root (docs/MODELS.md). ".staging" belongs to the installer.
FOLDERS = ("whisper", "visual", "sam2", "realesrgan", "rife", "deepfilter", "comfy", "ollama", "pyannote")
BUNDLES = Path(__file__).resolve().parent / "bundles"
SHA256 = re.compile(r"[0-9a-f]{64}")
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9._-]{1,63}")
# Room left on the models disk after an install (checked by the API and again by the worker).
FREE_SPACE_MARGIN_BYTES = 2 * 1024**3
# Every download hop (including redirects to the CDNs, such as us.aws.cdn.hf.co or
# release-assets.githubusercontent.com) must stay on these domains, over HTTPS. The SHA-256 check
# is what proves integrity; this keeps the installer away from any other host.
ALLOWED_DOMAINS = ("huggingface.co", "hf.co", "github.com", "githubusercontent.com", "storage.googleapis.com")


def host_allowed(host: str | None) -> bool:
    host = (host or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in ALLOWED_DOMAINS)


@dataclass(frozen=True)
class Source:
    url: str
    member: str | None = None  # zip member, read with HTTP range requests (no full archive download)
    archive_bytes: int | None = None


@dataclass(frozen=True)
class ModelFile:
    path: str  # POSIX path relative to the models root
    bytes: int
    sha256: str
    source: Source | None = None
    bundled: str | None = None  # file shipped in workers/model_manager/bundles
    executable: bool = False


@dataclass(frozen=True)
class ModelEntry:
    id: str
    title: str
    family: str
    purpose: str
    folder: str
    files: tuple[ModelFile, ...]
    license: str
    license_url: str
    commercial_use: str  # allowed | conditional | restricted
    runs_on: str  # cpu | cpu_gpu | gpu | comfy | ollama
    vram_gb: float | None
    ram_gb: float | None
    features: tuple[str, ...] = ()  # ids in the worker hardware report that load this model
    providers: tuple[str, ...] = ()  # generative providers that load this model
    required: bool = False
    # (canonical prefix, legacy prefix): files found only at the legacy place count as installed there.
    legacy_prefixes: tuple[tuple[str, str], ...] = ()
    generated: tuple[str, ...] = ()  # metadata the installer writes after verifying every file
    installable: bool = True
    note: str | None = None
    managed_by: str = "studio"  # studio | ollama | operator

    @property
    def size_bytes(self) -> int:
        return sum(item.bytes for item in self.files)


def _sam2_files() -> tuple[ModelFile, ...]:
    manifest = BUNDLES / "sam2.1-hiera-tiny.manifest.json"
    content = manifest.read_bytes()
    rows = json.loads(content)
    files = [ModelFile("sam2/manifest.json", len(content), _SAM2_MANIFEST_SHA, bundled=manifest.name)]
    for row in rows:
        if row["path"].startswith("source/"):
            upstream = row["path"].removeprefix("source/")
            files.append(ModelFile(
                f"sam2/{row['path']}", row["bytes"], row["sha256"],
                Source(f"https://raw.githubusercontent.com/facebookresearch/sam2/{row['commit']}/{upstream}")))
    files.append(ModelFile(
        "sam2/sam2.1_hiera_tiny.pt", 156_008_466, "7402e0d864fa82708a20fbd15bc84245c2f26dff0eb43a4b5b93452deb34be69",
        Source("https://huggingface.co/facebook/sam2.1-hiera-tiny/resolve/de431c4043854a71d8101e17995dfe596bf101a5/sam2.1_hiera_tiny.pt")))
    return tuple(files)


_SAM2_MANIFEST_SHA = "2351eca049dd08bd4c4d93c553192d1411d814ee8877227795dcad85f3f66994"
_RIFE_ZIP = Source("https://github.com/nihui/rife-ncnn-vulkan/releases/download/20221029/rife-ncnn-vulkan-20221029-ubuntu.zip",
                   archive_bytes=431_302_796)
_DEEPFILTER = "https://raw.githubusercontent.com/Rikorose/DeepFilterNet/978576a"
_BASICSR = "https://raw.githubusercontent.com/XPixelGroup/BasicSR/651835a1b9d38dbbdaf45750f56906be2364f01a"
_OPENCLIP = "https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K/resolve/1a25a446712ba5ee05982a381eed697ef9b435cf"
_MEDIAPIPE = "https://storage.googleapis.com/mediapipe-models"
# ComfyUI weights, pinned to the repository revision whose files were checked (07/10/2026).
_COMFY = {
    "diffusion_models/wan2.2_ti2v_5B_fp16.safetensors": (
        "Comfy-Org/Wan_2.2_ComfyUI_Repackaged", "ee6f4a40737a995bf5818954cfce6d59443b0f04",
        "split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors", 9_999_658_848,
        "456f901338bd9eadbded3828b819109a9b68e8a525ca5cf8d0049a69fcfeca1e"),
    "vae/wan2.2_vae.safetensors": (
        "Comfy-Org/Wan_2.2_ComfyUI_Repackaged", "ee6f4a40737a995bf5818954cfce6d59443b0f04",
        "split_files/vae/wan2.2_vae.safetensors", 1_409_400_960,
        "e40321bd36b9709991dae2530eb4ac303dd168276980d3e9bc4b6e2b75fed156"),
    "diffusion_models/wan2.1_vace_1.3B_fp16.safetensors": (
        "Comfy-Org/Wan_2.1_ComfyUI_repackaged", "123acf1cc74bccbb9bfff8ac1ee72edc08c2341d",
        "split_files/diffusion_models/wan2.1_vace_1.3B_fp16.safetensors", 4_309_519_800,
        "640ccc0577e6a5d4bb15cd91b11b699ef914fc55f126c5a1c544e152130784f2"),
    "vae/wan_2.1_vae.safetensors": (
        "Comfy-Org/Wan_2.1_ComfyUI_repackaged", "123acf1cc74bccbb9bfff8ac1ee72edc08c2341d",
        "split_files/vae/wan_2.1_vae.safetensors", 253_815_318,
        "2fc39d31359a4b0a64f55876d8ff7fa8d780956ae2cb13463b0223e15148976b"),
    "text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors": (
        "Comfy-Org/Wan_2.1_ComfyUI_repackaged", "123acf1cc74bccbb9bfff8ac1ee72edc08c2341d",
        "split_files/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors", 6_735_906_897,
        "c3355d30191f1f066b26d93fba017ae9809dce6c627dda5f6a66eaa651204f68"),
    "checkpoints/ltx-video-2b-v0.9.5.safetensors": (
        "Lightricks/LTX-Video", "8984fa25007f376c1a299016d0957a37a2f797bb",
        "ltx-video-2b-v0.9.5.safetensors", 6_340_729_500,
        "720d15c9f19f7d0f6b2a92bbbc34410e2cfb2f6856a100b38f734fbf973d4adf"),
    "text_encoders/t5xxl_fp16.safetensors": (
        "comfyanonymous/flux_text_encoders", "6af2a98e3f615bdfa612fbd85da93d1ed5f69ef5",
        "t5xxl_fp16.safetensors", 9_787_841_024,
        "6e480b09fae049a72d2a8c5fbccb8d3e92febeb233bbe9dfe7256958a9167635"),
}


def _comfy_files(provider_id: str) -> tuple[ModelFile, ...]:
    files = []
    for model in PROVIDERS[provider_id].models:
        repository, revision, path, size, digest = _COMFY[f"{model.folder}/{model.name}"]
        files.append(ModelFile(f"comfy/{model.folder}/{model.name}", size, digest,
                               Source(f"https://huggingface.co/{repository}/resolve/{revision}/{path}")))
    return tuple(files)


def _comfy_entry(provider_id: str, family: str, ram_gb: float) -> ModelEntry:
    provider = PROVIDERS[provider_id]
    return ModelEntry(
        id=provider_id.replace("_", "-"), title=provider.title, family=family,
        purpose="B-roll gerado por IA a partir de um quadro do clipe (ComfyUI).", folder="comfy",
        files=_comfy_files(provider_id), license=provider.license, license_url=provider.license_url,
        commercial_use=provider.commercial_use, runs_on="comfy", vram_gb=float(provider.min_vram_gb), ram_gb=ram_gb,
        providers=(provider_id,), note=provider.license_notes)


@cache
def catalog() -> dict[str, ModelEntry]:
    entries = (
        ModelEntry(
            id="whisper-tiny", title="Whisper tiny (faster-whisper)", family="transcription",
            purpose="Transcrição local das falas.", folder="whisper",
            files=tuple(ModelFile(f"whisper/tiny/{name}", size, digest,
                                  Source(WHISPER_LICENSE_URL if name == "LICENSE.openai-whisper" else f"{WHISPER_BASE_URL}/{name}"))
                        for name, (size, digest) in WHISPER_FILES.items()),
            license="MIT", license_url="https://huggingface.co/Systran/faster-whisper-tiny", commercial_use="allowed",
            runs_on="cpu", vram_gb=None, ram_gb=1.0, features=("transcription",), required=True,
            legacy_prefixes=(("whisper/tiny", "tiny"),), generated=("whisper/tiny/manifest.json",)),
        ModelEntry(
            id="openclip-vit-b-32", title="OpenCLIP ViT-B/32", family="vision",
            purpose="Busca visual semântica para escolher B-roll e cenas.", folder="visual",
            files=(ModelFile("visual/openclip.safetensors", 605_143_316,
                             "ac4f8c4b88af6d963118cbf40ad93176d092abbedfcb752601ae1866352656e6",
                             Source(f"{_OPENCLIP}/open_clip_model.safetensors")),),
            license="MIT", license_url="https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K",
            commercial_use="allowed", runs_on="cpu_gpu", vram_gb=1.0, ram_gb=2.0, features=("openclip",)),
        ModelEntry(
            id="mediapipe-landmarks", title="MediaPipe rosto e pose", family="vision",
            purpose="Detecta rosto e pose para enquadrar o assunto.", folder="visual",
            files=(ModelFile("visual/face.tflite", 229_746, "b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f",
                             Source(f"{_MEDIAPIPE}/face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite")),
                   ModelFile("visual/pose.task", 5_777_746, "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a",
                             Source(f"{_MEDIAPIPE}/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task"))),
            license="Apache-2.0", license_url="https://ai.google.dev/edge/mediapipe/solutions/vision/face_detector",
            commercial_use="allowed", runs_on="cpu", vram_gb=None, ram_gb=0.5, features=("mediapipe",)),
        ModelEntry(
            id="sam2-hiera-tiny", title="SAM 2.1 hiera tiny", family="segmentation",
            purpose="Recorte de objetos e pessoas (máscaras).", folder="sam2", files=_sam2_files(),
            license="Apache-2.0", license_url="https://github.com/facebookresearch/sam2", commercial_use="allowed",
            runs_on="cpu_gpu", vram_gb=1.0, ram_gb=2.0, features=("segmentation",)),
        ModelEntry(
            id="realesrgan-x4plus", title="Real-ESRGAN x4plus", family="restoration",
            purpose="Melhoria de resolução de quadros.", folder="realesrgan",
            files=(ModelFile("realesrgan/RealESRGAN_x4plus.pth", 67_040_989,
                             "4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1",
                             Source("https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth")),
                   ModelFile("realesrgan/BasicSR-LICENSE-APACHE2.txt", 11_350,
                             "5447872f21ddc29dc0dc060d5c885513c01c904e9da9931bba69898a6fb4d415",
                             Source(f"{_BASICSR}/LICENSE.txt"))),
            license="BSD-3-Clause", license_url="https://github.com/xinntao/Real-ESRGAN", commercial_use="allowed",
            runs_on="cpu_gpu", vram_gb=1.5, ram_gb=2.0, features=("upscale",)),
        ModelEntry(
            id="rife-v4-6", title="RIFE v4.6 (ncnn)", family="interpolation",
            purpose="Câmera lenta suave por interpolação de quadros.", folder="rife",
            files=(ModelFile("rife/rife_linux/rife-ncnn-vulkan", 9_892_352,
                             "5c256556195216ddfca103073b0fd37e33e154c8aa40666775fcae8d6a6580b4",
                             Source(_RIFE_ZIP.url, "rife-ncnn-vulkan-20221029-ubuntu/rife-ncnn-vulkan", _RIFE_ZIP.archive_bytes),
                             executable=True),
                   ModelFile("rife/rife_linux/LICENSE", 1_072, "a73beab18143600af0b10c6050a953ec233775ce31c2bf3373a794db535329fd",
                             Source(_RIFE_ZIP.url, "rife-ncnn-vulkan-20221029-ubuntu/LICENSE", _RIFE_ZIP.archive_bytes)),
                   ModelFile("rife/rife-v4.6/flownet.param", 16_532, "724569596bcd1e7b9fa50455c604777ebed99746d2ef40aa86e31b5725f1053c",
                             Source(_RIFE_ZIP.url, "rife-ncnn-vulkan-20221029-ubuntu/rife-v4.6/flownet.param", _RIFE_ZIP.archive_bytes)),
                   ModelFile("rife/rife-v4.6/flownet.bin", 10_614_320, "f334ed2260149ce0188a6dcf049844e8b0cdd912e01cbcfb63553157d2508958",
                             Source(_RIFE_ZIP.url, "rife-ncnn-vulkan-20221029-ubuntu/rife-v4.6/flownet.bin", _RIFE_ZIP.archive_bytes))),
            license="MIT", license_url="https://github.com/nihui/rife-ncnn-vulkan", commercial_use="allowed",
            runs_on="cpu", vram_gb=None, ram_gb=1.0, features=("interpolation",)),
        ModelEntry(
            id="deepfilternet3", title="DeepFilterNet 3", family="audio",
            purpose="Limpeza de ruído da voz.", folder="deepfilter",
            files=(ModelFile("deepfilter/deep-filter-linux", 36_417_296,
                             "70775e251eee44c0f2451a1e833326cf8bcbbe304d3e7cd12851e6fce72ef7da",
                             Source("https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/deep-filter-0.5.6-x86_64-unknown-linux-musl"),
                             executable=True),
                   ModelFile("deepfilter/DeepFilterNet3_onnx.tar.gz", 7_983_136,
                             "c94d91f70911001c946e0fabb4aa9adc37045f45a03b56008cb0c8244cb63616",
                             Source(f"{_DEEPFILTER}/models/DeepFilterNet3_onnx.tar.gz")),
                   ModelFile("deepfilter/LICENSE", 495, "f7ef673bf046d823dcd775bdd0768432bd8855f81d0e5e1290a0a48c42e2dca3",
                             Source(f"{_DEEPFILTER}/LICENSE")),
                   ModelFile("deepfilter/LICENSE-MIT", 1_083, "24e6bb09c928af8d8e56268082f87413247ce36b39dd5d33add2f9893968065e",
                             Source(f"{_DEEPFILTER}/LICENSE-MIT"))),
            license="MIT/Apache-2.0", license_url="https://github.com/Rikorose/DeepFilterNet", commercial_use="allowed",
            runs_on="cpu", vram_gb=None, ram_gb=0.5, features=("voice_enhancement",)),
        _comfy_entry("wan22_ti2v_5b", "generative_video", 16.0),
        _comfy_entry("wan21_vace_1_3b", "generative_edit", 12.0),
        _comfy_entry("ltxv_i2v", "generative_video", 16.0),
        ModelEntry(
            id="framepack-i2v", title=PROVIDERS["framepack_i2v"].title, family="generative_video",
            purpose="Vídeo longo a partir de imagem (FramePack).", folder="comfy", files=(),
            license=PROVIDERS["framepack_i2v"].license, license_url=PROVIDERS["framepack_i2v"].license_url,
            commercial_use=PROVIDERS["framepack_i2v"].commercial_use, runs_on="comfy",
            vram_gb=float(PROVIDERS["framepack_i2v"].min_vram_gb), ram_gb=None, providers=("framepack_i2v",),
            installable=False, managed_by="operator",
            note="Exige nós extras do ComfyUI que o Studio não instala; a licença dos pesos não vale na UE, no Reino Unido e na Coreia do Sul."),
        ModelEntry(
            id="wan-move", title=PROVIDERS["wan_move"].title, family="motion",
            purpose="Transferência de movimento (Wan-Move).", folder="comfy", files=(),
            license=PROVIDERS["wan_move"].license, license_url=PROVIDERS["wan_move"].license_url,
            commercial_use=PROVIDERS["wan_move"].commercial_use, runs_on="comfy",
            vram_gb=float(PROVIDERS["wan_move"].min_vram_gb), ram_gb=None, providers=("wan_move",),
            installable=False, managed_by="operator",
            note="Exige nós extras do ComfyUI que o Studio não instala; confirme a licença no repositório."),
        ModelEntry(
            id="pyannote-diarization", title="pyannote (separação de falantes)", family="audio",
            purpose="Separa quem fala em cada trecho.", folder="pyannote", files=(),
            license="MIT (pesos com termos de uso no Hugging Face)", license_url="https://huggingface.co/pyannote/speaker-diarization-3.1",
            commercial_use="conditional", runs_on="cpu_gpu", vram_gb=1.0, ram_gb=4.0, features=("speaker_analysis",),
            installable=False, managed_by="operator",
            note="Os pesos exigem aceitar os termos no Hugging Face com a sua conta; o Studio não faz isso por você."),
        ModelEntry(
            id="ollama-llm", title="LLM local (Ollama)", family="llm",
            purpose="Diretor de edição com IA.", folder="ollama", files=(),
            license="Conforme o modelo baixado no Ollama", license_url="https://ollama.com/library",
            commercial_use="conditional", runs_on="ollama", vram_gb=None, ram_gb=2.0, features=("ai_director",),
            installable=False, managed_by="ollama",
            note="Os modelos do Ollama são preparados como descrito em docs/OLLAMA_LOCAL.md."),
    )
    result = {entry.id: entry for entry in entries}
    _validate(result)
    return result


def _validate(entries: dict[str, ModelEntry]) -> None:
    """Fail at import time on any unsafe or inconsistent catalog row."""
    from urllib.parse import urlsplit

    seen: dict[str, ModelFile] = {}
    for entry in entries.values():
        if not IDENTIFIER.fullmatch(entry.id) or entry.folder not in FOLDERS:
            raise ValueError(f"invalid catalog entry {entry.id}")
        if entry.installable and (not entry.files or entry.managed_by != "studio"):
            raise ValueError(f"installable entry without files: {entry.id}")
        for item in (*entry.files, *(ModelFile(path, 1, "0" * 64) for path in entry.generated)):
            path = PurePosixPath(item.path)
            if (path.is_absolute() or ".." in path.parts or "\\" in item.path or path.parts[0] != entry.folder
                    or not SHA256.fullmatch(item.sha256) or item.bytes <= 0):
                raise ValueError(f"invalid catalog file {item.path}")
        for canonical, legacy in entry.legacy_prefixes:
            for prefix in (canonical, legacy):
                path = PurePosixPath(prefix)
                if path.is_absolute() or ".." in path.parts or "\\" in prefix or not prefix:
                    raise ValueError(f"invalid legacy prefix {prefix}")
            if not all(f.path.startswith(canonical + "/") for f in entry.files):
                raise ValueError(f"legacy prefix does not cover {entry.id}")
        for item in entry.files:
            if (item.source is None) == (item.bundled is None):
                raise ValueError(f"file needs exactly one origin: {item.path}")
            if item.source:
                url = urlsplit(item.source.url)
                if url.scheme != "https" or not host_allowed(url.hostname) or url.username or url.password or url.port:
                    raise ValueError(f"source not allowed: {item.path}")
                if (item.source.member is None) != (item.source.archive_bytes is None):
                    raise ValueError(f"archive member needs the archive size: {item.path}")
            previous = seen.setdefault(item.path, item)
            if (previous.bytes, previous.sha256) != (item.bytes, item.sha256):
                raise ValueError(f"conflicting identities for {item.path}")


def entry(model_id: str) -> ModelEntry | None:
    return catalog().get(model_id) if isinstance(model_id, str) else None


def owners(path: str) -> tuple[str, ...]:
    """Catalog entries that list ``path`` (shared files, such as a text encoder, have several)."""
    return tuple(item.id for item in catalog().values() if any(f.path == path for f in item.files))


@dataclass(frozen=True)
class CacheArea:
    id: str
    title: str
    path: str  # relative to the cache root
    note: str = ""
    extra: tuple[str, ...] = field(default_factory=tuple)


# Writable, disposable caches (docs/MODELS.md); each service owns its own volume.
CACHE_AREAS = (
    CacheArea("gpu", "Kernels CUDA/Triton do worker GPU", "gpu", "Recriados no próximo uso da GPU."),
    CacheArea("comfy", "Cache do ComfyUI", "comfy", "Recriado na próxima geração."),
    CacheArea("models", "Registros de verificação dos modelos", "models", "Recriados na próxima verificação."),
)
