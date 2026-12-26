from typing import Optional
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.database.models import ModelConfiguration
from app.schemas.schemas import ModelConfigurationSchema


def find_provider_settings(db: Session, provider: str) -> Optional[ModelConfiguration]:
    row = db.query(ModelConfiguration).filter(
        ModelConfiguration.provider == provider).first()
    if row is None:
        row = db.query(ModelConfiguration).filter(
            func.lower(ModelConfiguration.provider) == provider.lower()).first()
    return row


def stored_prompt_template(db: Session, provider: str) -> Optional[str]:
    row = find_provider_settings(db, provider)
    return row.prompt if row else None


class ModelSettingsRepository:
    def get_by_name(self, db: Session, provider: str) -> Optional[ModelConfigurationSchema]:
        config = find_provider_settings(db, provider)
        if config:
            return ModelConfigurationSchema.model_validate(config)
        return None

    def save(self, db: Session, config_schema: ModelConfigurationSchema) -> ModelConfigurationSchema:
        db_config = find_provider_settings(db, config_schema.provider)

        if db_config:
            db_config.api_keys = config_schema.api_keys
            db_config.model = config_schema.model
            db_config.prompt = config_schema.prompt
        else:
            db_config = ModelConfiguration(**config_schema.model_dump())
            db.add(db_config)

        db.commit()
        db.refresh(db_config)
        return ModelConfigurationSchema.model_validate(db_config)
