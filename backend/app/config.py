from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_name: str = "Royal Ghutrah AI Operations"
    environment: str = "development"
    admin_token: str = ""
    database_url: str = "sqlite:///./noon_ops.db"

settings = Settings()
