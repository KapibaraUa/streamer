"""Служебные маршруты для второго экземпляра приложения."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header

from streamer.web.app import AppContext, AppError, get_ctx
from streamer.web.dto import LoginUrlOut

router = APIRouter()


@router.post("/internal/login-url", response_model=LoginUrlOut)
async def login_url(x_instance_secret: str | None = Header(default=None),
                    ctx: AppContext = Depends(get_ctx)) -> LoginUrlOut:
    """Второй запуск приложения получает здесь ссылку входа (секрет из `instance.json`)."""
    if not ctx.security.check_instance_secret(x_instance_secret):
        raise AppError(401, "unauthorized", "Неверный секрет экземпляра")
    return LoginUrlOut(url=ctx.security.new_login_url())
