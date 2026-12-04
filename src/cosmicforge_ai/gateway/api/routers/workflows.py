"""Workflow status and cancel."""

from fastapi import APIRouter

router = APIRouter(prefix="/v1/workflows", tags=["workflows"])
