import psycopg
from fastapi import APIRouter, HTTPException, Response, status

from . import repository
from .schemas import Task, TaskCreate

router = APIRouter()


@router.get("/api/tasks", response_model=list[Task])
def list_tasks() -> list[dict]:
    return repository.list_tasks()


@router.post("/api/tasks", response_model=Task, status_code=status.HTTP_201_CREATED)
def create_tasks(body: TaskCreate) -> dict:
    try:
        return repository.create_task(body.model_dump())
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="Unique constraint violated") from exc
    except psycopg.errors.CheckViolation as exc:
        raise HTTPException(status_code=422, detail="Check constraint violated") from exc


@router.get("/api/tasks/{id}", response_model=Task)
def get_tasks(id: int) -> dict:
    task = repository.get_task(id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.put("/api/tasks/{id}", response_model=Task)
def update_tasks(id: int, body: TaskCreate) -> dict:
    try:
        task = repository.update_task(id, body.model_dump())
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="Unique constraint violated") from exc
    except psycopg.errors.CheckViolation as exc:
        raise HTTPException(status_code=422, detail="Check constraint violated") from exc

    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.delete("/api/tasks/{id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tasks(id: int) -> Response:
    deleted = repository.delete_task(id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Task not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
