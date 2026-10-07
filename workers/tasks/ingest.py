from backend.core.settings import Settings
from workers.celery_app import app
from workers.tasks.assets import process_asset_job
from workers.tasks.download import process_download_job
from workers.tasks.generative import process_generative_job
from workers.tasks.music import MusicValidationRequest, validate_music_asset
from workers.tasks.processing import process_job


@app.task(name="studio.ingest", ignore_result=True)
def ingest(job_id: str):
    process_job(job_id, Settings())


@app.task(name="studio.download_video", ignore_result=True)
def download_video(job_id: str):
    process_download_job(job_id, Settings())


@app.task(name="studio.rendering", ignore_result=True)
def rendering(job_id: str):
    process_job(job_id, Settings())


@app.task(name="studio.scoring", ignore_result=True)
def scoring(job_id: str):
    process_job(job_id, Settings())


@app.task(name="studio.assets", ignore_result=True)
def assets(job_id: str):
    process_asset_job(job_id, Settings())


@app.task(name="studio.music_validation", ignore_result=True)
def music_validation(payload: dict):
    request = MusicValidationRequest.model_validate(payload)
    validate_music_asset(request.asset_id, Settings())


@app.task(name="studio.generative", ignore_result=True)
def generative(job_id: str):
    process_generative_job(job_id, Settings())
