"""Health probes and the Services panel (docs/CLOUD_MODE.md)."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Response
from starlette.responses import JSONResponse

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.services.health import SERVICES, HealthService


def register_health_routes(app, settings, sessions, storage, *, service: HealthService | None = None):
    health = service or HealthService(settings, sessions, storage)
    app.state.health = health

    @app.get("/health/{name}")
    def probe(name: str):
        """For load balancers and monitors: only the status, never a reason or detail."""
        if name not in SERVICES:
            raise DomainError("NOT_FOUND", "Serviço desconhecido.", 404)
        status = health.check(name)["status"]
        return JSONResponse({"status": status}, status_code=503 if status == "down" else 200,
                            headers={"Cache-Control": "no-store"})

    @app.get("/v1/system/services")
    def services(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        return health.summary()
