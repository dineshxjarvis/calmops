from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
	APP_NAME: str = "CalmOps"
	APP_VERSION: str = "0.1.0"
	DEBUG: bool = True
	DATABASE_URL: str
	MIGRATION_DATABASE_URL: str | None = None
	REDIS_URL: str = "redis://localhost:6379/0"
	REDIS_ENABLED: bool = False
	REDIS_USERNAME: str | None = None
	REDIS_PASSWORD: SecretStr | None = None
	REDIS_PASSWORD_FILE: str | None = None
	REDIS_CONNECT_TIMEOUT_SECONDS: float = Field(default=1.0, gt=0)
	REDIS_SOCKET_TIMEOUT_SECONDS: float = Field(default=7.0, gt=0)
	REDIS_HEALTH_CHECK_INTERVAL_SECONDS: int = Field(default=30, ge=0)
	REDIS_MAX_CONNECTIONS: int = Field(default=20, gt=0)
	TELEMETRY_PENDING_OUTBOX_LIMIT: int = Field(default=10_000, gt=0)

	model_config = SettingsConfigDict(
		env_file=".env",
		extra="ignore",
	)


settings = Settings()
