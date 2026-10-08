from fnmatch import fnmatchcase

from celery import Celery
from kombu import Exchange, Queue

# Queues are named after the machine role that consumes them (docs/SERVICE_SPLIT.md).
QUEUE_CPU = "cpu"
QUEUE_CPU_LIGHT = "cpu-light"
QUEUE_IO = "io"
QUEUE_MOTION = "motion"
QUEUE_GPU = "gpu"
QUEUE_GENERATIVE = "generative"
QUEUE_MODELS = "models"
QUEUE_MAIL = "mail"

# Compatibility map: queue names used before the split. Each role keeps consuming its old
# names, so messages published by a previous API version are never stranded during a rollout.
LEGACY_QUEUES = {"gpu_heavy": QUEUE_CPU, "media": QUEUE_CPU, "io_light": QUEUE_CPU_LIGHT, "downloads": QUEUE_IO}

ROLE_QUEUES = {
    "cpu": (QUEUE_CPU, "gpu_heavy", "media"),
    "cpu-light": (QUEUE_CPU_LIGHT, "io_light"),
    "io": (QUEUE_IO, "downloads"),
    "motion": (QUEUE_MOTION,),
    "gpu": (QUEUE_GPU,),
    "generative": (QUEUE_GENERATIVE,),
    "models": (QUEUE_MODELS,),
    "mail": (QUEUE_MAIL,),
}

# Task modules imported by each worker role. "all" is the historical single-image behavior
# (also used by tests that start a worker directly). The motion image has no FFmpeg pipeline,
# ASR or vision stack, so it only imports its own task module.
ROLE_TASK_MODULES = {
    "all": ("workers.tasks.ingest",),
    "cpu": ("workers.tasks.ingest",),
    "cpu-light": ("workers.tasks.ingest",),
    "io": ("workers.tasks.ingest",),
    "motion": ("workers.tasks.motion_entry",),
    "gpu": ("workers.tasks.gpu_entry",),
    "generative": ("workers.tasks.ingest", "workers.tasks.generative_entry"),
    "models": ("workers.tasks.models_entry",),
    "mail": ("workers.tasks.mail_entry",),
}

TASK_ROUTES = {
    "studio.download_video": QUEUE_IO,
    "studio.assets": QUEUE_IO,
    "studio.rendering": QUEUE_CPU,
    "studio.reframing*": QUEUE_CPU,
    "studio.scoring": QUEUE_CPU_LIGHT,
    "studio.llm*": QUEUE_CPU_LIGHT,
    "studio.ingest": QUEUE_CPU,
    "studio.music_validation": QUEUE_CPU_LIGHT,
    "studio.motion*": QUEUE_MOTION,
    "studio.gpu*": QUEUE_GPU,
    "studio.generative": QUEUE_GENERATIVE,
    "studio.models*": QUEUE_MODELS,
    "studio.mail*": QUEUE_MAIL,
}


def role_queues() -> tuple[Queue, ...]:
    """One direct exchange per queue, so a message reaches only its own queue.

    A bare ``Queue(name)`` is bound to Celery's default exchange with the default routing key,
    which made every message fan out to every declared queue (the job lease hid the duplicates,
    but any worker could take any job). The ``studio.`` exchange names never collide with those
    old bindings still stored in Redis."""
    names = dict.fromkeys(name for queues in ROLE_QUEUES.values() for name in queues)
    return tuple(Queue(name, Exchange(f"studio.{name}", type="direct"), routing_key=name) for name in names)


def create_celery(settings, *, role: str = "all") -> Celery:
    """``settings`` needs only the broker URL and timeouts, so the motion role can run without
    database credentials (see ``workers.motion.settings``)."""
    app = Celery(
        "studio", broker=settings.redis_url.get_secret_value(), include=list(ROLE_TASK_MODULES[role])
    )
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        worker_concurrency=1,
        broker_transport_options={"visibility_timeout": settings.broker_visibility_timeout},
        visibility_timeout=settings.broker_visibility_timeout,
        broker_connection_timeout=3,
        broker_connection_retry_on_startup=True,
        task_publish_retry=False,
        task_soft_time_limit=settings.execution_timeout + 15,
        task_time_limit=settings.execution_timeout + 30,
        task_default_queue=QUEUE_CPU,
        task_queues=role_queues(),
        task_create_missing_queues=True,
        task_routes={name: {"queue": queue} for name, queue in TASK_ROUTES.items()},
        timezone="UTC",
        enable_utc=True,
        worker_hijack_root_logger=False,
    )
    return app


def task_for_pipeline(pipeline: str) -> str:
    if pipeline == "asset_generative":
        # ComfyUI jobs never reach the download worker, the only one with internet access.
        return "studio.generative"
    if pipeline.startswith("asset_"):
        return "studio.assets"
    if pipeline == "download":
        return "studio.download_video"
    if pipeline == "render":
        return "studio.rendering"
    if pipeline == "analysis":
        return "studio.scoring"
    return "studio.ingest"


def make_publisher(settings, sessions=None):
    celery = create_celery(settings)

    def publish(job_id: str):
        task = "studio.ingest"
        if sessions is not None:
            from uuid import UUID

            from backend.models import ProcessingJob

            with sessions() as session:
                job = session.get(ProcessingJob, UUID(job_id))
                if job is None:
                    raise ValueError("Unknown job")
                task = task_for_pipeline(job.configuration.get("pipeline", "media_preparation"))
        celery.send_task(task, args=[job_id], task_id=job_id)

    return publish


def make_task_sender(settings):
    """Publishes a named task (routed by ``TASK_ROUTES``) with an expiry, so a message that
    waited longer than its caller is discarded instead of doing stale work."""
    celery = create_celery(settings)

    def send(name: str, payload: dict, *, expires_seconds: int):
        if not any(fnmatchcase(name, pattern) for pattern in TASK_ROUTES):
            raise ValueError("Unknown task")
        celery.send_task(name, args=[payload], expires=expires_seconds)

    return send
