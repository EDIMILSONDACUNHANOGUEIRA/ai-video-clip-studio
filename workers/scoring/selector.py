from math import isfinite

from workers.scoring.control import AnalysisError, finite_number, interval, positive_duration


class ClipSelector:
    def __init__(self, *, max_iou=0.15, max_overlap_ratio=0.20, region_penalty=10.0):
        if (
            not finite_number(max_iou)
            or not 0 <= max_iou <= 1
            or not finite_number(max_overlap_ratio)
            or not 0 <= max_overlap_ratio <= 1
            or not finite_number(region_penalty)
            or region_penalty < 0
        ):
            raise AnalysisError("INVALID_SELECTION_CONFIGURATION")
        self.max_iou, self.max_overlap_ratio, self.region_penalty = (
            max_iou,
            max_overlap_ratio,
            region_penalty,
        )

    def conflict(self, left: dict, right: dict) -> bool:
        overlap = max(
            0, min(left["end_us"], right["end_us"]) - max(left["start_us"], right["start_us"])
        )
        if overlap == 0:
            return False
        ld, rd = left["end_us"] - left["start_us"], right["end_us"] - right["start_us"]
        union = ld + rd - overlap
        return overlap / union > self.max_iou or overlap / min(ld, rd) > self.max_overlap_ratio

    def select(self, candidates: list[dict], *, duration_us: int, max_clips=3) -> list[dict]:
        duration_us = positive_duration(duration_us)
        if (
            not isinstance(max_clips, int)
            or isinstance(max_clips, bool)
            or not 1 <= max_clips <= 20
        ):
            raise AnalysisError("INVALID_CLIP_COUNT")
        result = [
            {**candidate, "selected": False, "selection_rank": None} for candidate in candidates
        ]
        for candidate in result:
            interval(candidate["start_us"], candidate["end_us"], duration_us)
            score = candidate.get("score")
            if score is not None and (
                not isinstance(score, (int, float))
                or isinstance(score, bool)
                or not isfinite(score)
                or not 0 <= score <= 100
            ):
                raise AnalysisError("INVALID_CANDIDATE_SCORE")
        chosen, used_regions = [], set()
        regions = min(max_clips, 8)

        def region(candidate):
            return min(regions - 1, candidate["start_us"] * regions // duration_us)

        for rank in range(1, max_clips + 1):
            eligible = [
                candidate
                for candidate in result
                if candidate.get("score") is not None
                and not candidate["selected"]
                and not any(self.conflict(candidate, other) for other in chosen)
            ]
            if not eligible:
                break
            best = min(
                eligible,
                key=lambda candidate: (
                    -(
                        candidate["score"]
                        - self.region_penalty * int(region(candidate) in used_regions)
                    ),
                    -candidate["score"],
                    candidate["start_us"],
                    candidate["end_us"],
                ),
            )
            best["selected"], best["selection_rank"] = True, rank
            chosen.append(best)
            used_regions.add(region(best))
        return result
