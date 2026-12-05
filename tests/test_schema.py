from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from streamer.edl.schema import Project, Template, default_project

SHA = "sha256:" + "a" * 64


def base() -> dict[str, Any]:
    return default_project("c1", width=1920, height=1080, duration_ms=60_000).model_dump()


@pytest.mark.parametrize("path,value", [
    (("edl_version",), 2),
    (("layout", "main_height_ratio"), 0.8),
    (("canvas", "fps"), 50),
    (("filters", "saturation"), 2.0),
    (("filters", "brightness"), -0.5),
    (("subtitles", "style", "size_px"), 10),
    (("subtitles", "style", "primary"), "white"),
    (("subtitles", "style", "max_chars_per_line"), 50),
    (("subtitles", "style", "font"), "C:/Windows/Fonts/arial.ttf"),
    (("source", "crop", "w"), 63),
    (("source", "crop", "x"), 3),
    (("music",), {"asset": SHA, "gain_db": 10}),
    (("banner",), {"asset": SHA, "x": 900, "y": 0, "w": 300}),
    (("background",), {"asset": "../../etc/passwd"}),
])
def test_out_of_range_rejected(path: tuple[str, ...], value: Any) -> None:
    data = base()
    node = data
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value
    with pytest.raises(ValidationError):
        Project.model_validate(data)


def test_unknown_field_and_long_cue_rejected() -> None:
    data = base()
    data["extra"] = 1
    with pytest.raises(ValidationError):
        Project.model_validate(data)
    data = base()
    data["subtitles"]["cues"] = [{"start_ms": 0, "end_ms": 100, "text": "x" * 201}]
    with pytest.raises(ValidationError):
        Project.model_validate(data)


def test_check_against_clip() -> None:
    p = Project.model_validate(base())
    p.check_against_clip(width=1920, height=1080, duration_ms=60_000)
    with pytest.raises(ValueError):
        p.check_against_clip(width=1280, height=720, duration_ms=60_000)
    with pytest.raises(ValueError):
        p.check_against_clip(width=1920, height=1080, duration_ms=30_000)


def test_template_roundtrip_keeps_source_and_cues() -> None:
    data = base()
    data["source"]["in_ms"] = 5000
    data["subtitles"]["cues"] = [{"start_ms": 6000, "end_ms": 7000, "text": "привет"}]
    data["layout"] = {"preset": "split_top_bottom", "main_height_ratio": 0.6}
    data["background"] = {"asset": SHA, "start_ms": 0, "mode": "loop"}
    project = Project.model_validate(data)
    tpl = project.extract_template()
    assert "source" not in tpl.model_dump() and "cues" not in tpl.model_dump()["subtitles"]
    assert tpl.asset_refs() == {SHA}

    other = Project.model_validate(base())
    applied = tpl.apply_to(other)
    assert applied.layout.preset == "split_top_bottom"
    assert applied.source == other.source and applied.subtitles.cues == []
    assert Template.model_validate(tpl.model_dump()) == tpl
