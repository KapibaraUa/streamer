from __future__ import annotations

from pathlib import Path

import pytest

from streamer.edl.compiler import (
    ALLOWED_FILTERS,
    ENCODERS,
    AssetMeta,
    Export,
    Inputs,
    Preview,
    Snapshot,
    UniqValues,
    compile_args,
    filters_used,
)
from streamer.edl.schema import Project, default_project

BG = "sha256:" + "b" * 64
MUSIC = "sha256:" + "c" * 64
BANNER = "sha256:" + "d" * 64
ASSETS = {
    BG: AssetMeta(Path("A:/assets/bb/" + "b" * 64 + ".norm.mp4"), 1080, 1920, 30_000),
    MUSIC: AssetMeta(Path("A:/assets/cc/" + "c" * 64 + ".mp3"), duration_ms=90_000),
    BANNER: AssetMeta(Path("A:/assets/dd/" + "d" * 64 + ".png"), 800, 400),
}


def full_project() -> Project:
    p = default_project("clip-1", width=1920, height=1080, duration_ms=60_000).model_dump()
    p["source"].update(in_ms=10_000, out_ms=40_000)
    p["layout"] = {"preset": "split_top_bottom", "main_height_ratio": 0.5}
    p["background"] = {"asset": BG, "start_ms": 1000, "mode": "loop"}
    p["music"] = {"asset": MUSIC, "start_ms": 0, "gain_db": -18, "duck_under_speech": True}
    p["banner"] = {"asset": BANNER, "x": 90, "y": 1800, "w": 900, "from_ms": 12_000,
                   "to_ms": None}
    p["filters"] = {"sharpen": 0.3, "saturation": 1.1, "contrast": 1.0, "brightness": 0.0}
    p["subtitles"]["cues"] = [{"start_ms": 11_000, "end_ms": 12_000,
                               "text": "drawtext=text=boom;[x]"}]
    return Project.model_validate(p)


def inputs() -> Inputs:
    return Inputs(Path("C:/data/clips/clip-1/source.mp4"), True, 48000, ASSETS, True)


def graph(argv: list[str]) -> str:
    return argv[argv.index("-filter_complex") + 1]


@pytest.mark.parametrize("mode", [Snapshot(15_000), Preview(), Export()])
@pytest.mark.parametrize("encoder", ENCODERS)
def test_whitelist_and_no_edl_strings(mode: Snapshot | Preview | Export, encoder: str) -> None:
    argv = compile_args(full_project(), mode, inputs(), encoder=encoder)
    assert filters_used(graph(argv)) <= ALLOWED_FILTERS
    joined = " ".join(argv)
    assert "drawtext" not in joined and "boom" not in joined
    # Пути ассетов — только построенные из хэша.
    for meta in ASSETS.values():
        if f"-i {meta.path}" in joined:
            assert meta.path.name.split(".")[0] in {"b" * 64, "c" * 64, "d" * 64}


def test_export_args() -> None:
    argv = compile_args(full_project(), Export(), inputs(), encoder="h264_nvenc")
    g = graph(argv)
    assert "trim=start=10:end=40,setpts=(PTS-10/TB)/1" in g
    assert "crop=1080:960" in g and "pad=1080:1920:0:0:black" in g  # верхняя половина
    assert "overlay=0:960" in g                                      # фон снизу
    assert "scale=900:-2" in g and "overlay=90:1470" in g            # баннер поднят до края
    assert "enable='gte(t,2)'" in g
    assert "subtitles=filename=subs.ass:fontsdir=fonts" in g
    assert "sidechaincompress" in g and "amix=inputs=2:duration=first:normalize=0" in g
    assert "afade=t=out:st=29:d=1" in g
    assert argv[argv.index("-c:v") + 1] == "h264_nvenc"
    i = argv.index("-preset")
    assert argv[i:i + 6] == ["-preset", "p5", "-rc", "vbr", "-cq", "21"]
    assert argv[argv.index("-g") + 1] == "120"
    assert argv[argv.index("-t") + 1] == "30"
    for flag in ("-map_metadata", "-map_chapters", "+bitexact", "+faststart"):
        assert flag in argv
    assert "scale=540:960" not in g
    bg_input = argv.index("-stream_loop")
    assert argv[bg_input + 2:bg_input + 4] == ["-ss", "1"]


def test_preview_scales_last_and_fast_preset() -> None:
    argv = compile_args(full_project(), Preview(), inputs(), encoder="libx264")
    assert "[withsub]scale=540:960[vout]" in graph(argv)
    assert argv[argv.index("-preset") + 1] == "ultrafast"


def test_snapshot_variant_c() -> None:
    argv = compile_args(full_project(), Snapshot(15_000), inputs(), output="snap.jpg")
    assert argv[argv.index("-ss") + 1] == "15"
    assert "-copyts" in argv and "-start_at_zero" in argv
    g = graph(argv)
    assert "setpts=(PTS-10/TB)/1" in g          # время графа = T − in
    assert "setpts=PTS-STARTPTS+5/TB" in g       # фон сдвинут на то же время
    assert argv[-1] == "snap.jpg" and "-frames:v" in argv and "-an" in argv
    assert "[0:a]" not in g


def test_full_layout_without_assets_or_audio() -> None:
    p = default_project("c", width=1280, height=720, duration_ms=20_000)
    argv = compile_args(p, Export(), Inputs(Path("s.mp4"), False, None))
    g = graph(argv)
    assert "force_original_aspect_ratio=decrease" in g and "pad=1080:1920:(ow-iw)/2" in g
    assert "-c:a" not in argv and "subtitles" not in g


def test_speed_and_pitch_formula() -> None:
    u = UniqValues(speed=1.03, pitch=1.02)
    argv = compile_args(full_project(), Export(), inputs(), uniq=u)
    g = graph(argv)
    assert "setpts=(PTS-10/TB)/1.03" in g
    assert "asetrate=48960,aresample=48000,atempo=1.009804" in g
    assert argv[argv.index("-t") + 1] == "29.126214"


def test_values_are_clamped() -> None:
    u = UniqValues(speed=10, noise=100, crop_pct=0.5, hue_deg=90)
    g = graph(compile_args(full_project(), Export(), inputs(), uniq=u))
    assert "/2[" not in g and "setpts=(PTS-10/TB)/2" in g
    assert "noise=alls=10" in g and "hue=h=10" in g


def test_probe_error_message() -> None:
    from streamer.render.encoders import probe_error

    text = ("ffmpeg.EXE завершился с кодом 1: [AMF @ 000002d68f8b1240] DLL amfrt64.dll failed "
            "to open\n[vost#0:0/h264_amf @ 0x1] Error while opening encoder\nConversion failed!")
    assert probe_error(text) == "DLL amfrt64.dll failed to open"
