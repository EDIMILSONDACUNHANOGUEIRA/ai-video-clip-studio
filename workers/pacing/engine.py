"""Suggestions only. This component never mutates source text or media."""


class PacingEngine:
    def suggest(self, audio_result: dict, transcript: dict) -> dict:
        suggestions = [dict(item) for item in audio_result.get("suggestions", [])]
        for segment in transcript.get("segments", []):
            for word in segment.get("words") or []:
                token = word.get("text", word.get("word", "")).strip().lower().strip(".,!?;:")
                if token in {"uh", "hum", "hmm", "hã"}:
                    suggestions.append(
                        {
                            "kind": "POSSIBLE_HESITATION",
                            "start_us": word["start_us"],
                            "end_us": word["end_us"],
                            "requires_review": True,
                            "automatic_removal": False,
                        }
                    )
        return {
            "version": "pacing-suggestions-v1",
            "automatic_removal": False,
            "suggestions": sorted(
                suggestions, key=lambda item: (item["start_us"], item["end_us"], item["kind"])
            ),
        }
