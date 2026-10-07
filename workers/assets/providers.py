"""Provider metadata is untrusted; expose only normalized, licensed candidates."""

import json
from abc import ABC, abstractmethod
from urllib.parse import urlencode, urlsplit

from backend.schemas.assets import PUBLIC_TOPICS
from workers.assets.transport import AssetError, AssetHTTP, allowed_url


class MediaAssetProvider(ABC):
    @abstractmethod
    def search(self, topic, kind): ...


class BrollProvider(MediaAssetProvider):
    pass


class ImageAssetProvider(MediaAssetProvider):
    pass


class SoundEffectProvider(BrollProvider):
    pass


class LocalMediaAssetProvider(MediaAssetProvider):
    """Project ownership and checksum validation happen in the existing resolver."""

    def __init__(self, assets):
        self.assets = tuple(assets)

    def search(self, topic, kind):
        return [
            a
            for a in self.assets
            if a.get("topic") == topic
            and a.get("kind") == kind
            and a.get("authorization_declared") is True
            and a.get("provider") == "local"
            and a.get("license") == "owned"
        ][:8]


class LocalSoundProvider(LocalMediaAssetProvider, SoundEffectProvider):
    pass


def origin_url(value, host):
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme == "https"
            and parsed.hostname == host
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        ):
            return value[:500]
    except (ValueError, TypeError):
        pass
    raise ValueError("Invalid origin")


def candidate(provider, row, kind, topic, *, download_url, author, origin, license, license_url):
    if (
        not allowed_url(download_url, provider, "media")
        or type(row["id"]) is not int
        or row["id"] <= 0
    ):
        raise ValueError("Invalid candidate")
    if not isinstance(author, str) or not 1 <= len(author) <= 200:
        raise ValueError("Invalid author")
    return {
        "id": str(row["id"]),
        "provider": provider,
        "kind": kind,
        "topic": topic,
        "author": author,
        "origin": origin,
        "license": license,
        "license_url": license_url,
        "download_url": download_url,
        "attribution": f"{author} · {provider} · {license}",
        "policy_version": "2026-10-03",
        "quality": "preview" if provider == "freesound" else "selected",
    }


class PexelsProvider(ImageAssetProvider):
    def __init__(self, key, http=None):
        self.key, self.http = key, http or AssetHTTP()

    def search(self, topic, kind):
        endpoint = "videos/search" if kind == "video" else "search"
        query = urlencode({"query": PUBLIC_TOPICS[topic], "per_page": 8, "orientation": "portrait"})
        data = self.http.json(
            f"https://api.pexels.com/v1/{endpoint}?{query}",
            provider="pexels",
            headers={"Authorization": self.key},
        )
        result = []
        for row in data.get("videos" if kind == "video" else "photos", [])[:8]:
            try:
                if kind == "video":
                    if not 0 < float(row["duration"]) <= 60:
                        continue
                    files = [
                        f
                        for f in row["video_files"]
                        if f.get("file_type") == "video/mp4"
                        and type(f.get("width")) is int
                        and type(f.get("height")) is int
                        and 16 <= f["width"] <= 1920
                        and 16 <= f["height"] <= 1920
                        and allowed_url(f.get("link"), "pexels", "media")
                    ]
                    selected = min(files, key=lambda f: abs(f["height"] - 720))
                    author, url = row["user"]["name"], selected["link"]
                else:
                    author, url = row["photographer"], row["src"]["large"]
                result.append(
                    candidate(
                        "pexels",
                        row,
                        kind,
                        topic,
                        download_url=url,
                        author=author,
                        origin=origin_url(row["url"], "www.pexels.com"),
                        license="Pexels",
                        license_url="https://www.pexels.com/license/",
                    )
                )
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
        return result


LICENSES = {
    "https://creativecommons.org/publicdomain/zero/1.0/": "CC0-1.0",
    "https://creativecommons.org/licenses/by/4.0/": "CC-BY-4.0",
    "https://creativecommons.org/licenses/by/3.0/": "CC-BY-3.0",
}


class FreesoundProvider(SoundEffectProvider):
    def __init__(self, key, http=None):
        self.key, self.http = key, http or AssetHTTP()

    def search(self, topic, kind):
        query = urlencode(
            {
                "query": PUBLIC_TOPICS[topic],
                "page_size": 8,
                "filter": "duration:[0.01 TO 2]",
                "fields": "id,name,username,license,duration,previews,url",
            }
        )
        data = self.http.json(
            f"https://freesound.org/apiv2/search/?{query}",
            provider="freesound",
            headers={"Authorization": f"Token {self.key}"},
        )
        result = []
        for row in data.get("results", [])[:8]:
            try:
                # Some old records contain HTTP license links; canonicalize only this fixed host.
                license_url = row["license"].replace(
                    "http://creativecommons.org/", "https://creativecommons.org/", 1
                )
                license = LICENSES[license_url]
                if not 0.01 <= float(row["duration"]) <= 2:
                    continue
                result.append(
                    candidate(
                        "freesound",
                        row,
                        "sound",
                        topic,
                        download_url=row["previews"]["preview-hq-mp3"],
                        author=row["username"],
                        origin=origin_url(row["url"], "freesound.org"),
                        license=license,
                        license_url=license_url,
                    )
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return result


class ElevenLabsProvider:
    def __init__(self, key, http=None):
        self.key, self.http = key, http or AssetHTTP()

    def generate(self, topic, max_bytes):
        # Fixed public prompts only; no voice, transcript, file or user text is uploaded.
        prompt = f"A single {PUBLIC_TOPICS[topic]} sound effect, no speech, no music."
        return self.http.request(
            "https://api.elevenlabs.io/v1/sound-generation?output_format=mp3_44100_128",
            provider="elevenlabs",
            headers={"xi-api-key": self.key, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "text": prompt,
                    "duration_seconds": 1.0,
                    "prompt_influence": 0.3,
                    "loop": False,
                    "model_id": "eleven_text_to_sound_v2",
                }
            ).encode(),
            max_bytes=max_bytes,
        )


def provider_for(settings, name, http):
    if not getattr(settings, f"{name}_enabled"):
        raise AssetError("ASSET_PROVIDER_DISABLED")
    key = getattr(settings, f"{name}_api_key").get_secret_value()
    if not key:
        raise AssetError("ASSET_KEY_REQUIRED")
    return {
        "pexels": PexelsProvider,
        "freesound": FreesoundProvider,
        "elevenlabs": ElevenLabsProvider,
    }[name](key, http)
