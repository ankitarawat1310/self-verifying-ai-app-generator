from psycopg import errors as pg_errors
from fastapi import APIRouter, HTTPException, Response

from . import repository
from .schemas import Task, TaskCreate

router = APIRouter()


@router.get("/api/tasks", response_model=list[Task])
def list_tasks():
    return repository.list_tasks()


@router.post("/api/tasks", response_model=Task, status_code=201)
def create_tasks(body: TaskCreate):
    try:
        return repository.create_task(body.model_dump())
    except pg_errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="A unique field value already exists") from exc
    except pg_errors.CheckViolation as exc:
        raise HTTPException(status_code=422, detail="Validation error") from exc
    except pg_errors.ForeignKeyViolation as exc:
        raise HTTPException(status_code=422, detail="Validation error") from exc


@router.get("/api/tasks/{id}", response_model=Task)
def get_tasks(id: int):
    task = repository.get_task(id)
    if task is None:
        raise HTTPException(status_code=404, detail="Not found")
    return task


@router.put("/api/tasks/{id}", response_model=Task)
def update_tasks(id: int, body: TaskCreate):
    try:
        task = repository.update_task(id, body.model_dump())
    except pg_errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="A unique field value already exists") from exc
    except pg_errors.CheckViolation as exc:
        raise HTTPException(status_code=422, detail="Validation error") from exc
    except pg_errors.ForeignKeyViolation as exc:
        raise HTTPException(status_code=422, detail="Validation error") from exc

    if task is None:
        raise HTTPException(status_code=404, detail="Not found")
    return task


@router.delete("/api/tasks/{id}", status_code=204)
def delete_tasks(id: int):
    deleted = repository.delete_task(id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Not found")
    return Response(status_code=204)
