"""Shared FastAPI dependencies (app-scoped collaborators)."""

from __future__ import annotations

from fastapi import Request

from .http import UpstreamClient
from .webhook import WebhookSender


def get_upstream(request: Request) -> UpstreamClient:
    return request.app.state.upstream


def get_sender(request: Request) -> WebhookSender:
    return request.app.state.sender
