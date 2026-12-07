from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .projects import ProjectError

router = APIRouter()


class NewProject(BaseModel):
    path: str = Field(min_length=1, max_length=500)
    name: str | None = Field(default=None, max_length=40)
    use: bool = True


@router.get("/projects")
async def list_projects(request: Request):
    return request.app.state.projects.listing()


@router.post("/projects", status_code=201)
async def add_project(body: NewProject, request: Request):
    pm = request.app.state.projects
    try:
        name = pm.add(body.path, body.name)
        if body.use:
            pm.use(name)
    except ProjectError as e:
        raise HTTPException(400, str(e)) from None
    return pm.listing()


@router.post("/projects/{name}/use")
async def use_project(name: str, request: Request):
    pm = request.app.state.projects
    try:
        pm.use(name)
    except ProjectError as e:
        raise HTTPException(404, str(e)) from None
    return pm.listing()


@router.delete("/projects/{name}")
async def remove_project(name: str, request: Request):
    pm = request.app.state.projects
    try:
        pm.remove(name)
    except ProjectError as e:
        raise HTTPException(400, str(e)) from None
    return pm.listing()
