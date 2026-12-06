from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1.evidence import router as evidence_router
from app.api.v1.incidents import router as incidents_router
from app.api.v1.services import router as services_router
from app.api.v1.telemetry import router as telemetry_router
from app.core.database import get_db
from app.core.config import settings
from app.core.redis import RedisConnectionManager
from app.integrations.redis_streams import RedisStreams


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
	manager = RedisConnectionManager(settings) if settings.REDIS_ENABLED else None
	try:
		if manager is not None:
			await manager.connect()
			application.state.redis_streams = RedisStreams(
				manager.client,
				socket_timeout_seconds=(
					manager.configuration.socket_timeout_seconds
				),
			)
		yield
	finally:
		if manager is not None:
			await manager.close()

app = FastAPI(
	title="CalmOps API",
	description="AI-powered Incident Management and Controlled Recovery Platform",
	version="0.1.0",
	lifespan=lifespan,
)
app.include_router(services_router)
app.include_router(incidents_router)
app.include_router(evidence_router)
app.include_router(telemetry_router)

# Temporary local frontend development configuration.
app.add_middleware(
	CORSMiddleware,
	allow_origins=["http://localhost:3000"],
	allow_credentials=True,
	allow_methods=["*"],
	allow_headers=["*"],
)


@app.get("/")
async def root():
	return {
		"name": "CalmOps",
		"message": "CalmOps backend is running",
		"version": "0.1.0",
	}


@app.get("/health")
async def health_check():
	return {
		"status": "healthy",
		"service": "calmops-backend",
	}


@app.get("/api/v1/db-health")
def database_health(db: Session = Depends(get_db)):
	try:
		db.execute(text("SELECT 1"))
		return {
			"status": "connected",
			"database": "PostgreSQL",
			"message": "CalmOps database connection successful",
		}
	except Exception:
		raise HTTPException(
			status_code=503,
			detail="PostgreSQL connection unavailable",
		)
