import asyncio
import json
from uuid import UUID, uuid4

from backend.models import Video
from backend.services.realtime import attach_notifications, project_events


def test_notification_only_after_commit_and_without_private_payload(
    application, client, auth, project_id
):
    published = []
    attach_notifications(
        application.state.session_factory,
        lambda project, resources: published.append((project, resources)),
    )
    with application.state.session_factory() as session:
        video = Video(
            id=uuid4(),
            project_id=UUID(project_id),
            storage_key="fixture/secret.mp4",
            checksum="0" * 64,
            bytes=0,
            mime_type="video/mp4",
            original_name="private-title",
            status="QUARANTINED",
            media_metadata={},
        )
        session.add(video)
        session.flush()
        assert published == []
        session.rollback()
    assert published == []
    with application.state.session_factory.begin() as session:
        session.add(
            Video(
                id=uuid4(),
                project_id=UUID(project_id),
                storage_key="fixture/video.mp4",
                checksum="0" * 64,
                bytes=0,
                mime_type="video/mp4",
                original_name="private-title",
                status="QUARANTINED",
                media_metadata={},
            )
        )
        session.flush()
        assert published == []
    assert published == [(project_id, ["videos"])]
    assert "private-title" not in json.dumps(published)


def test_stream_ownership_and_auth(client, auth, project_id):
    assert client.get(f"/v1/projects/{project_id}/events/stream").status_code == 401
    assert client.get(f"/v1/projects/{uuid4()}/events/stream", headers=auth).status_code == 404


def test_stream_initial_snapshot_notice_and_disconnect_closes_connections(settings):
    closed = []

    class Subscription:
        async def subscribe(self, channel):
            pass

        async def aclose(self):
            closed.append("subscription")

    class Broker:
        def pubsub(self):
            return Subscription()

        async def aclose(self):
            closed.append("broker")

    class Request:
        async def is_disconnected(self):
            return True

    async def exercise():
        stream = project_events(
            Request(), settings, uuid4(), redis_factory=lambda *a, **k: Broker()
        )
        initial = await anext(stream)
        assert "event: update" in initial and all(
            resource in initial for resource in ("jobs", "videos", "clips")
        )
        assert [item async for item in stream] == []

    asyncio.run(exercise())
    assert closed == ["subscription", "broker"]
