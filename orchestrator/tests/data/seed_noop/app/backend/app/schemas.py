"""Generated from the frozen contract. Do not edit: regenerate from contract.json."""

from datetime import date, datetime  # noqa: F401

from pydantic import BaseModel, ConfigDict, Field


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=255, min_length=1, pattern=r'\S')
    description: str | None = Field(default=None)
    priority: int = Field(strict=True, ge=1.0, le=3.0)
    completed: bool | None = Field(default=None, strict=True)


class Task(TaskCreate):
    model_config = ConfigDict(extra="ignore")
    id: int
    created_at: datetime
