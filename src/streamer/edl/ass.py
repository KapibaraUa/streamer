"""Субтитры ASS из реплик проекта.

Время реплики в файле — время графа: `(t − in_ms) / speed` (план, «Контракт композиции»).
Текст реплик попадает только сюда, в argv `ffmpeg` его нет.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

from streamer.edl.schema import Cue, SubtitleStyle

FALLBACK_FONT = "Arial"
_WORD_JOINER = "⁠"


def ass_time(ms: float) -> str:
    cs = max(0, round(ms / 10))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    """`#RRGGBB` → `&HAABBGGRR`."""
    r, g, b = hex_rgb[1:3], hex_rgb[3:5], hex_rgb[5:7]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def escape_text(text: str) -> str:
    """Текст пользователя не может включить теги ASS: `{`/`}` экранируются, после `\\`
    ставится невидимый разделитель (иначе `\\N`, `\\h` сработали бы как команды)."""
    out = text.replace("\r\n", "\n").replace("\r", "\n")
    out = out.replace("\\", "\\" + _WORD_JOINER)
    out = out.replace("{", "\\{").replace("}", "\\}")
    return out


def wrap(text: str, max_chars: int) -> list[str]:
    """Перенос по словам: строки не длиннее `max_chars` (длинное слово — целиком)."""
    lines: list[str] = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split():
            if cur and len(cur) + 1 + len(word) > max_chars:
                lines.append(cur)
                cur = word
            else:
                cur = f"{cur} {word}" if cur else word
        lines.append(cur)
    return [line for line in lines if line] or [""]


def build_ass(style: SubtitleStyle, cues: Sequence[Cue], *, speed: float, in_ms: int,
              out_ms: int, font_family: str | None) -> str:
    bold = 0 if font_family else -1  # у встроенного шрифта начертание уже жирное
    font = (font_family or FALLBACK_FONT).replace(",", " ")
    lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font},{style.size_px},{ass_color(style.primary)},"
        f"{ass_color(style.primary)},{ass_color(style.outline)},&H00000000,{bold},0,0,0,"
        f"100,100,0,0,1,{style.outline_px},0,2,60,60,{style.margin_v_px},1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for cue in sorted(cues, key=lambda c: c.start_ms):
        a, b = max(cue.start_ms, in_ms), min(cue.end_ms, out_ms)
        if b <= a:
            continue
        text = cue.text.upper() if style.uppercase else cue.text
        body = "\\N".join(escape_text(line) for line in wrap(text, style.max_chars_per_line))
        lines.append(f"Dialogue: 0,{ass_time((a - in_ms) / speed)},"
                     f"{ass_time((b - in_ms) / speed)},Default,,0,0,0,,{body}")
    return "\n".join(lines) + "\n"


def missing_glyphs(font_path: Path, texts: Iterable[str]) -> list[str]:
    """Символы реплик, которых нет в `cmap` шрифта (пробелы не считаются)."""
    from fontTools.ttLib import TTFont

    with TTFont(str(font_path), lazy=True) as font:
        cmap = font.getBestCmap() or {}
    chars = {ch for t in texts for ch in t if not ch.isspace()}
    return sorted(ch for ch in chars if ord(ch) not in cmap)
