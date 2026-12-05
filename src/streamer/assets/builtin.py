"""Встроенный шаблон и шрифт.

При каждом запуске шаблон `builtin` обновляется из `resources/default_template.json`
(его нельзя править в интерфейсе — только скопировать). Если рядом лежит встроенный
шрифт (`resources/fonts/*.ttf`), он импортируется в библиотеку и прописывается в шаблон;
иначе `font` остаётся `null`, и рендер берёт системный Arial Bold.

Шаблон для новых клипов — служебная настройка `_default_template` (id), по умолчанию `builtin`.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from streamer import config, paths
from streamer.assets.library import AssetError, AssetLibrary, to_ref
from streamer.db import Database, repo
from streamer.edl.schema import Template

log = logging.getLogger(__name__)

BUILTIN_ID = "builtin"
BUILTIN_NAME = "По умолчанию"
DEFAULT_KEY = "_default_template"


def load_default_body(resources: Path | None = None) -> dict[str, object]:
    path = (resources / "default_template.json") if resources else paths.resource_path(
        "default_template.json")
    body: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return body


async def ensure(db: Database, library: AssetLibrary, *,
                 resources: Path | None = None) -> Template:
    body = load_default_body(resources)
    fonts_dir = (resources or paths.resource_path("")) / "fonts"
    font_files = sorted(fonts_dir.glob("*.ttf")) + sorted(fonts_dir.glob("*.otf"))
    if font_files:
        try:
            imported = await library.import_file(font_files[0], font_files[0].name)
            style = body["subtitles"]["style"]  # type: ignore[index]
            style["font"] = to_ref(imported.asset["sha256"])
        except AssetError as e:
            log.warning("встроенный шрифт не импортирован: %s", e.message)
    template = Template.model_validate(body)
    await db.run(repo.templates_upsert, template_id=BUILTIN_ID, name=BUILTIN_NAME,
                 body=template.model_dump(), origin="builtin")
    return template


async def default_template(db: Database) -> Template | None:
    """Шаблон для новых клипов; при ошибке — None (клип создаётся без шаблона)."""
    wanted = await db.run(config.get_internal, DEFAULT_KEY, BUILTIN_ID)
    for template_id in dict.fromkeys([str(wanted), BUILTIN_ID]):
        row = await db.run(repo.templates_get, template_id)
        if row is None:
            continue
        try:
            return Template.model_validate(row["body"])
        except ValueError:
            log.warning("шаблон %s не проходит проверку схемы", template_id)
    return None
