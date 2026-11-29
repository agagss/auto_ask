"""
gui/appearance.py - the font of Agent Console (set in ⚙️ Settings, top right of gui/gui.py).

A font style is either built in (BUILTIN_FONTS: CSS font stacks of fonts the system
already has, plus "theme" = Gradio's own font) or a font file you put in gui/fonts/
(.woff2, .woff, .ttf, .otf). The files are grouped into families by name:
"Inter-Regular.ttf" and "Inter-Bold.ttf" become one family "Inter" (weights 400 and 700),
a variable font "Inter[opsz,wght].ttf" covers every weight. Each family is offered in the
Font style list as "📁 <family>" and served to the page by Gradio (the folder must be in
launch(allowed_paths=...)). app_font_css() returns the <style> that applies the chosen
size and style to the whole page; tutorial.py uses font_family_css() for its page.
"""
import re
from pathlib import Path
from urllib.parse import quote

FONTS_DIR = Path(__file__).resolve().parent / "fonts"   # drop font files here

# Font file suffix -> CSS format() name. (.ttc collections are not supported by browsers.)
FONT_EXTS = {".woff2": "woff2", ".woff": "woff", ".ttf": "truetype", ".otf": "opentype"}

# Font size in px: (smallest, default, largest). The default keeps Gradio's own sizes; the
# others scale every text size of the page by size / default.
FONT_SIZES = (12, 15, 26)

# Gradio's default theme text sizes (px) at FONT_SIZES' default, scaled by app_font_css.
THEME_TEXT_SIZES = {"xxs": 9, "xs": 10, "sm": 12, "md": 14, "lg": 16, "xl": 22, "xxl": 26}

# Fonts for Chinese text, appended to every stack, so both languages always render.
CJK_FALLBACK = "'PingFang SC', 'Microsoft YaHei', 'Noto Sans CJK SC', 'Source Han Sans SC'"

# key -> (English label, Chinese label, CSS font-family; None = keep the theme's font).
BUILTIN_FONTS = {
    "theme": ("Theme default", "主题默认", None),
    "sans": ("Sans-serif (system)", "无衬线（系统）",
             "system-ui, -apple-system, 'Segoe UI', Roboto, 'Noto Sans', "
             f"{CJK_FALLBACK}, sans-serif"),
    "serif": ("Serif", "衬线",
              "Georgia, 'Times New Roman', 'Noto Serif', 'Songti SC', SimSun, "
              "'Noto Serif CJK SC', serif"),
    "mono": ("Monospace", "等宽",
             "ui-monospace, 'SF Mono', Menlo, Consolas, 'DejaVu Sans Mono', "
             "'Noto Sans Mono CJK SC', monospace"),
    "rounded": ("Rounded", "圆体",
                "ui-rounded, 'SF Pro Rounded', 'Nunito', 'Varela Round', 'Yuanti SC', "
                f"{CJK_FALLBACK}, sans-serif"),
    "readable": ("Easy reading", "易读",
                 "Verdana, 'Atkinson Hyperlegible', Tahoma, 'Noto Sans', "
                 f"{CJK_FALLBACK}, sans-serif"),
}
DEFAULT_FONT_STYLE = "theme"
LOCAL_PREFIX = "file:"          # style key of a gui/fonts/ family: "file:<family>"

# Weight / style words at the end of a font file name ("Inter-SemiBoldItalic").
WEIGHT_WORDS = {
    "thin": 100, "hairline": 100, "extralight": 200, "ultralight": 200, "light": 300,
    "regular": 400, "normal": 400, "book": 400, "roman": 400, "medium": 500,
    "semibold": 600, "demibold": 600, "bold": 700, "extrabold": 800, "ultrabold": 800,
    "heavy": 900, "black": 900,
}


def _face_of(path: Path) -> tuple[str, str, str]:
    """
    Inputs: path (Path) - a font file in FONTS_DIR.
    Output: (family, weight, style) - the family name from the file name (weight / style
    words and a variable font's "[axes]" removed, "_" / "-" as spaces), the CSS
    font-weight ("400", "700", or "100 900" for a variable font) and font-style
    ("normal" / "italic").
    """
    stem = path.stem
    variable = "[" in stem or re.search(r"(?i)variable|[-_]vf$", stem) is not None
    stem = re.sub(r"\[.*?\]", "", stem)
    stem = re.sub(r"(?i)[-_ ]?(variablefont|variable|vf)([-_ ].*)?$", "", stem)
    words = re.split(r"[-_ ]+", stem.strip("-_ "))
    style, weight = "normal", None
    while len(words) > 1:
        last = words[-1].lower()
        if last.endswith("italic") or last.endswith("oblique"):
            style = "italic"
            last = re.sub(r"(italic|oblique)$", "", last)
        if last in WEIGHT_WORDS:
            weight = WEIGHT_WORDS[last]
        elif last:
            break
        words.pop()
    family = " ".join(words).replace("'", "").replace('"', "").strip() or path.stem
    return family, "100 900" if variable else str(weight or 400), style


def local_fonts(folder: Path | None = None) -> dict[str, list[dict]]:
    """
    Inputs: folder (Path | None) - where font files are looked for (subfolders included;
    None = FONTS_DIR).
    Output: dict family -> list of faces {"path", "format", "weight", "style"}, families in
    name order; {} when the folder is missing or holds no font file.
    """
    folder = FONTS_DIR if folder is None else folder
    families: dict[str, list[dict]] = {}
    if not folder.is_dir():
        return families
    for path in sorted(folder.rglob("*")):
        fmt = FONT_EXTS.get(path.suffix.lower())
        if fmt is None or not path.is_file():
            continue
        family, weight, style = _face_of(path)
        families.setdefault(family, []).append(
            {"path": path, "format": fmt, "weight": weight, "style": style})
    return dict(sorted(families.items(), key=lambda kv: kv[0].lower()))


def font_style_choices(lang: str = "en") -> list[tuple[str, str]]:
    """
    Inputs: lang (str) - "en" or "zh".
    Output: list[(label, key)] - the Font style list: the built-in styles, then one
    "📁 <family>" entry per family in gui/fonts/ (re-scanned on every call, so a file
    dropped in shows up the next time Settings is opened).
    """
    i = 1 if lang == "zh" else 0
    choices = [(names[i], key) for key, (*names, _css) in BUILTIN_FONTS.items()]
    return choices + [(f"📁 {family}", LOCAL_PREFIX + family) for family in local_fonts()]


def clean_font(font_size, font_style) -> tuple[int, str]:
    """
    Inputs: font_size (int | float | str | None); font_style (str | None) - a style key.
    Output: (size, style) - the size as an int within FONT_SIZES (the default when it
    cannot be read) and a style that exists (a built-in key, or a gui/fonts/ family that
    is still there; DEFAULT_FONT_STYLE otherwise).
    """
    low, default, high = FONT_SIZES
    try:
        size = int(round(float(font_size)))
    except (TypeError, ValueError):
        size = default
    size = min(max(size, low), high)
    style = font_style if isinstance(font_style, str) else ""
    if style not in BUILTIN_FONTS:
        if not (style.startswith(LOCAL_PREFIX) and style[len(LOCAL_PREFIX):] in local_fonts()):
            style = DEFAULT_FONT_STYLE
    return size, style


def _css_name(family: str) -> str:
    """
    Inputs: family (str) - a gui/fonts/ family. Output: str - its @font-face name, prefixed
    so it never clashes with an installed font of the same name.
    """
    return f"AC {family}"


def font_family_css(style: str) -> str | None:
    """
    Inputs: style (str) - a clean_font() style key.
    Output: str | None - its CSS font-family value (a gui/fonts/ family first, then the
    system sans-serif stack as fallback); None for "theme" (keep the theme's font).
    """
    if style.startswith(LOCAL_PREFIX):
        return f"'{_css_name(style[len(LOCAL_PREFIX):])}', {BUILTIN_FONTS['sans'][2]}"
    return BUILTIN_FONTS.get(style, BUILTIN_FONTS[DEFAULT_FONT_STYLE])[2]


def file_url(path: Path) -> str:
    """
    Inputs: path (Path) - a file inside an allowed_paths folder of the Gradio app.
    Output: str - the relative URL Gradio serves it at ("gradio_api/file=..." on Gradio 5+,
    "file=..." before).
    """
    try:
        import gradio
        major = int(gradio.__version__.split(".")[0])
    except Exception:
        major = 5
    prefix = "gradio_api/file=" if major >= 5 else "file="
    return prefix + quote(path.resolve().as_posix(), safe="/:")


def font_face_css(style: str) -> str:
    """
    Inputs: style (str) - a clean_font() style key.
    Output: str - the @font-face rules of a gui/fonts/ family (one per file); "" for a
    built-in style.
    """
    if not style.startswith(LOCAL_PREFIX):
        return ""
    family = style[len(LOCAL_PREFIX):]
    return "".join(
        f"@font-face {{ font-family: '{_css_name(family)}'; "
        f"src: url('{file_url(face['path'])}') format('{face['format']}'); "
        f"font-weight: {face['weight']}; font-style: {face['style']}; font-display: swap; }}\n"
        for face in local_fonts().get(family, []))


def app_font_css(font_size=None, font_style=None) -> str:
    """
    Inputs: font_size (int | None) - px (FONT_SIZES; the default keeps Gradio's sizes);
    font_style (str | None) - a style key.
    Output: str - a <style> element for the whole page: the font's @font-face rules, every
    Gradio text size scaled by size / default (theme variables on :root), and the font family on the page's text,
    buttons and inputs (code and logs in <pre>/<code> keep their monospace font). "" when
    both are the defaults (nothing to change).
    """
    size, style = clean_font(font_size, font_style)
    family = font_family_css(style)
    rules = [font_face_css(style)]
    if size != FONT_SIZES[1]:
        scale = size / FONT_SIZES[1]
        # On :root (and .dark), where the theme defines them: the theme's own sizes made
        # of them (button, label, prose ...) are worked out there too.
        sizes = " ".join(f"--text-{k}: {round(v * scale, 1)}px !important;"
                         for k, v in THEME_TEXT_SIZES.items())
        rules.append(f":root, .dark {{ {sizes} }}\n")
    if family:
        rules.append(
            f".gradio-container {{ --font: {family}; font-family: {family} !important; }}\n"
            ".gradio-container :is(button, input, textarea, select, label, .prose, .prose *)"
            f":not(code, pre, code *, pre *) {{ font-family: {family} !important; }}\n")
    css = "".join(rules)
    return f"<style>{css}</style>" if css else ""
