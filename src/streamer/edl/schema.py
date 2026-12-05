"""Проект клипа (EDL JSON) и шаблон: модели и ограничения полей.

Шаблон — тот же формат без `source` и `subtitles.cues`. Применение шаблона меняет всё,
кроме исходника (отрезок и кроп остаются в проекте) и реплик.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EDL_VERSION = 1
CANVAS_W, CANVAS_H = 1080, 1920

AssetRef = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
Color = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Canvas(_Model):
    w: Literal[1080] = 1080
    h: Literal[1920] = 1920
    fps: Literal[30, 60] = 60


class Crop(_Model):
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(ge=64)
    h: int = Field(ge=64)

    @field_validator("x", "y", "w", "h")
    @classmethod
    def _even(cls, v: int) -> int:
        if v % 2:
            raise ValueError("значение должно быть чётным")
        return v


class Source(_Model):
    clip_id: str
    in_ms: int = Field(ge=0)
    out_ms: int = Field(gt=0)
    crop: Crop

    @model_validator(mode="after")
    def _order(self) -> Source:
        if self.out_ms - self.in_ms < 1000:
            raise ValueError("отрезок клипа короче 1 с")
        return self


class Layout(_Model):
    preset: Literal["full", "split_top_bottom", "split_bottom_top"] = "full"
    main_height_ratio: float = Field(default=0.5, ge=0.3, le=0.7)


class Background(_Model):
    asset: AssetRef
    start_ms: int = Field(default=0, ge=0)
    mode: Literal["loop"] = "loop"


class Music(_Model):
    asset: AssetRef
    start_ms: int = Field(default=0, ge=0)
    gain_db: float = Field(default=-18, ge=-40, le=6)
    duck_under_speech: bool = True


class Banner(_Model):
    asset: AssetRef
    x: int = Field(ge=0)
    y: int = Field(ge=0, le=CANVAS_H)
    w: int = Field(ge=100, le=CANVAS_W)
    from_ms: int = Field(default=0, ge=0)
    to_ms: int | None = None

    @model_validator(mode="after")
    def _inside(self) -> Banner:
        if self.x + self.w > CANVAS_W:
            raise ValueError("баннер выходит за правый край холста")
        if self.to_ms is not None and self.to_ms <= self.from_ms:
            raise ValueError("баннер: to_ms должно быть больше from_ms")
        return self


class SubtitleStyle(_Model):
    font: AssetRef | None = None          # None — встроенный шрифт
    size_px: int = Field(default=72, ge=24, le=160)
    primary: Color = "#FFFFFF"
    outline: Color = "#000000"
    outline_px: int = Field(default=6, ge=0, le=20)
    margin_v_px: int = Field(default=700, ge=0, le=CANVAS_H)
    max_chars_per_line: int = Field(default=24, ge=8, le=40)
    uppercase: bool = False


class Cue(_Model):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    text: str = Field(max_length=200)

    @model_validator(mode="after")
    def _order(self) -> Cue:
        if self.end_ms <= self.start_ms:
            raise ValueError("реплика: конец раньше начала")
        return self


class Subtitles(_Model):
    style: SubtitleStyle = Field(default_factory=SubtitleStyle)
    cues: list[Cue] = Field(default_factory=list)


class TemplateSubtitles(_Model):
    style: SubtitleStyle = Field(default_factory=SubtitleStyle)


class Filters(_Model):
    sharpen: float = Field(default=0.0, ge=0, le=1)
    saturation: float = Field(default=1.0, ge=0.5, le=1.5)
    contrast: float = Field(default=1.0, ge=0.5, le=1.5)
    brightness: float = Field(default=0.0, ge=-0.2, le=0.2)


class Uniq(_Model):
    profile: Literal["off", "light", "medium", "strong"] = "off"
    seed: int | None = None


class _Body(_Model):
    edl_version: int = EDL_VERSION
    canvas: Canvas = Field(default_factory=Canvas)
    layout: Layout = Field(default_factory=Layout)
    background: Background | None = None
    music: Music | None = None
    banner: Banner | None = None
    filters: Filters = Field(default_factory=Filters)
    uniq: Uniq = Field(default_factory=Uniq)

    @field_validator("edl_version")
    @classmethod
    def _version(cls, v: int) -> int:
        if v > EDL_VERSION:
            raise ValueError(f"проект версии {v} новее приложения (поддерживается {EDL_VERSION})")
        if v < 1:
            raise ValueError("неверная версия проекта")
        return v


class Project(_Body):
    source: Source
    subtitles: Subtitles = Field(default_factory=Subtitles)

    def check_against_clip(self, *, width: int | None, height: int | None,
                           duration_ms: int) -> None:
        """Проверки, которым нужны свойства исходника (из `clips` и карты времени)."""
        c = self.source.crop
        if width is not None and c.x + c.w > width:
            raise ValueError("кроп выходит за ширину исходника")
        if height is not None and c.y + c.h > height:
            raise ValueError("кроп выходит за высоту исходника")
        if self.source.out_ms > duration_ms:
            raise ValueError("out_ms больше длительности клипа")


    def extract_template(self) -> Template:
        body = self.model_dump(exclude={"source", "subtitles"})
        body["subtitles"] = {"style": self.subtitles.style.model_dump()}
        body["uniq"]["seed"] = None
        return Template.model_validate(body)

    def asset_refs(self) -> set[str]:
        return _asset_refs(self)


class Template(_Body):
    subtitles: TemplateSubtitles = Field(default_factory=TemplateSubtitles)

    def apply_to(self, project: Project) -> Project:
        body = self.model_dump()
        body["source"] = project.source.model_dump()
        body["canvas"] = project.canvas.model_dump()  # частота кадров — от исходника
        body["subtitles"] = {"style": body["subtitles"]["style"],
                             "cues": [c.model_dump() for c in project.subtitles.cues]}
        body["uniq"]["seed"] = None
        return Project.model_validate(body)

    def asset_refs(self) -> set[str]:
        return _asset_refs(self)


def _asset_refs(body: _Body) -> set[str]:
    refs = {x.asset for x in (body.background, body.music, body.banner) if x is not None}
    font = body.subtitles.style.font if isinstance(body, Project | Template) else None
    if font:
        refs.add(font)
    return refs


def default_project(clip_id: str, *, width: int, height: int, duration_ms: int,
                    fps: float | None = None) -> Project:
    """Начальный проект этапа 2: без шаблона, весь кадр, весь клип."""
    w, h = width - width % 2, height - height % 2
    canvas_fps: Any = 30 if fps is not None and fps <= 31 else 60
    return Project(
        canvas=Canvas(fps=canvas_fps),
        source=Source(clip_id=clip_id, in_ms=0, out_ms=duration_ms,
                      crop=Crop(x=0, y=0, w=w, h=h)),
    )
