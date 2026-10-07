"""The director proposes bounded tool references; it cannot execute code or assets."""

import hashlib

from backend.schemas.agents import DirectedEdit, EditingPlan, ToolCall
from backend.schemas.editing import EditDecisionList
from backend.schemas.understanding import VideoUnderstanding
from workers.ai_editor.director import AIEditingDirector
from workers.ai_editor.understanding import VideoUnderstandingAgent


class DirectorAgent(AIEditingDirector):
    def direct(
        self, context, options=None, *, understanding=None, images=(), visual_catalog=()
    ) -> EditingPlan:
        understanding = VideoUnderstanding.model_validate(
            (
                understanding
                or VideoUnderstandingAgent().analyze(
                    context, category=options.category if options else None
                )
            ).model_dump()
        )
        if any(
            getattr(context, k) != getattr(understanding, k)
            for k in ("video_id", "start_us", "end_us")
        ):
            raise ValueError("Understanding source mismatch")
        if images and (
            not isinstance(images, tuple)
            or len(images) != len(understanding.visual.frames)
            or any(
                type(image) is not bytes or hashlib.sha256(image).hexdigest() != frame.sha256
                for image, frame in zip(images, understanding.visual.frames, strict=True)
            )
        ):
            raise ValueError("Private image bytes must match measured visual evidence")
        directed = self.replay(
            self.plan(
                context,
                options,
                understanding=understanding,
                images=images,
                visual_catalog=visual_catalog,
            )
        )
        return EditingPlan(**directed.model_dump(), understanding=understanding)

    @staticmethod
    def replay(plan: EditDecisionList) -> DirectedEdit:
        # Existing saved plans use the same validated tools without another LLM call.
        plan = EditDecisionList.model_validate(plan.model_dump())
        return DirectedEdit(
            plan=plan,
            calls=[ToolCall(tool=d.action.type, decision=i) for i, d in enumerate(plan.timeline)],
        )
