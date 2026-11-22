"""
image_protocol.py - small images an LLM writes as an RGB matrix.

The LLM sends one code window per image:

    ```
    ### This is a new img file:assets/icon.png
    [[[255,0,0],[0,255,0],[0,0,255]],
     [[0,0,0],[128,128,128],[255,255,255]]]
    ```

The content is ONE h x w matrix (h rows, w pixels per row, row 0 = top),
each pixel [r, g, b] or [r, g, b, a] with values 0-255. The window replaces
the whole image.

  * parse_image_window()   - recognises such a window (used by ReplyProtocol)
  * parse_matrix()         - matrix text -> validated rows (errors are written
                             for the LLM, so they can be sent back to it)
  * encode_png()           - pure-Python PNG writer (zlib + struct, no Pillow)
  * matrix_to_image_bytes()- matrix text + file extension -> file bytes;
                             .png needs nothing, other formats need Pillow
  * main()                 - command line: turn a saved LLM reply, or a bare
                             matrix file, into image files

Command line:
    python -m local.image_protocol reply.txt --base my_project
        writes every "### This is a new img file:" window of reply.txt,
        paths relative to --base (default: the current folder)
    python -m local.image_protocol matrix.json --out pic.png
        writes one bare matrix (no header) to pic.png
"""
import argparse
import ast
import io
import json
import re
import struct
import sys
import zlib
from pathlib import Path

# First line of an image window. Loose on purpose: "new img file", "new image
# file", "an new img file", optional closing ###.
IMG_HEADER_RE = re.compile(
    r"^[ \t]*###[ \t]*(?:this[ \t]+is[ \t]+)?(?:an?[ \t]+)?new[ \t]*(?:img|image)[ \t]*file"
    r"[ \t]*:[ \t]*(?P<path>[^\r\n]*?)[ \t]*(?:###)?[ \t]*$",
    re.IGNORECASE,
)
README_RE = re.compile(r"\A\s*'''.*?'''\s*", re.DOTALL)
TRAILING_COMMA_RE = re.compile(r",\s*(?=[\]\)])")

MAX_SIDE = 128          # rows / columns at most
MAX_PIXELS = 128 * 128  # pixels at most
PNG_EXTS = (".png",)
PILLOW_FORMATS = {      # extension -> Pillow format name
    ".bmp": "BMP", ".gif": "GIF", ".jpg": "JPEG", ".jpeg": "JPEG",
    ".webp": "WEBP", ".ico": "ICO", ".tif": "TIFF", ".tiff": "TIFF",
}
IMAGE_EXTS = PNG_EXTS + tuple(PILLOW_FORMATS)


class ImageMatrixError(ValueError):
    """A matrix that cannot become an image; the message is written for the LLM."""


def parse_image_window(window: str) -> dict | None:
    """
    Inputs: window (str) - the content of one code window.
    Output: dict|None - {"kind": "image", "path": str, "body": str} when the
    window's first non-blank line is "### This is a new img file:{path}"; body
    is the rest of the window (a leading ''' README ''' removed). None when the
    window is not an image window (or the header has no path).
    """
    lines = window.strip("\r\n").splitlines()
    first = next((i for i, l in enumerate(lines) if l.strip()), None)
    if first is None:
        return None
    m = IMG_HEADER_RE.match(lines[first])
    if not m:
        return None
    path = m.group("path").strip().strip("`'\"")
    if not path:
        return None
    body = README_RE.sub("", "\n".join(lines[first + 1:]), count=1)
    return {"kind": "image", "path": path, "body": body}


def _load_matrix_text(text: str):
    """
    Inputs: text (str) - the matrix as the LLM wrote it.
    Output: object - the decoded nested lists. Text before the first "[" and
    after the last "]" is dropped, trailing commas are allowed; JSON is tried
    first, then a Python literal (tuples are fine). Raises ImageMatrixError.
    """
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < start:
        raise ImageMatrixError("no matrix found: the content must be [[[r,g,b], ...], ...]")
    core = TRAILING_COMMA_RE.sub("", text[start:end + 1])
    try:
        return json.loads(core)
    except ValueError:
        pass
    try:
        return ast.literal_eval(core)
    except (ValueError, SyntaxError, MemoryError, RecursionError) as e:
        raise ImageMatrixError(f"the matrix is not valid JSON ({type(e).__name__}); "
                               "write it as [[[r,g,b], ...], ...] with numbers only") from None


def _channel(v, y: int, x: int) -> int:
    """
    Inputs: v - one channel value; y, x (int) - pixel position for messages.
    Output: int - the value 0-255 (a float is rounded). Raises ImageMatrixError.
    """
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ImageMatrixError(f"pixel [row {y}, col {x}] has a non-number value {v!r}")
    n = round(v)
    if not 0 <= n <= 255:
        raise ImageMatrixError(f"pixel [row {y}, col {x}] has value {v!r}; values are 0-255")
    return n


def parse_matrix(text: str) -> tuple[list[list[tuple[int, ...]]], int]:
    """
    Inputs: text (str) - an h x w matrix of [r,g,b] / [r,g,b,a] pixels.
    Output: (rows, channels) - rows[y][x] is a tuple of ints 0-255; channels is
    3 (RGB) or 4 (RGBA: when any pixel has alpha, RGB pixels get alpha 255).
    Raises ImageMatrixError when the matrix is empty, not rectangular, larger
    than MAX_SIDE / MAX_PIXELS, or holds a bad pixel.
    """
    data = _load_matrix_text(text)
    if not isinstance(data, (list, tuple)) or not data:
        raise ImageMatrixError("the matrix is empty")
    if all(isinstance(p, (int, float)) for p in data):
        raise ImageMatrixError("the content is one pixel list, not a matrix: "
                               "use h rows of w [r,g,b] pixels, [[[r,g,b], ...], ...]")

    h = len(data)
    first = data[0]
    if not isinstance(first, (list, tuple)) or not first:
        raise ImageMatrixError("row 0 is not a list of pixels")
    w = len(first)
    if h > MAX_SIDE or w > MAX_SIDE or h * w > MAX_PIXELS:
        raise ImageMatrixError(f"the image is {h}x{w}; at most {MAX_SIDE}x{MAX_SIDE} pixels")

    rows: list[list[tuple[int, ...]]] = []
    channels = 3
    for y, row in enumerate(data):
        if not isinstance(row, (list, tuple)):
            raise ImageMatrixError(f"row {y} is not a list of pixels")
        if len(row) != w:
            raise ImageMatrixError(f"row {y} has {len(row)} pixels but row 0 has {w}; "
                                   "every row must have the same length")
        out = []
        for x, px in enumerate(row):
            if not isinstance(px, (list, tuple)) or len(px) not in (3, 4):
                raise ImageMatrixError(f"pixel [row {y}, col {x}] is {px!r}; "
                                       "a pixel is [r, g, b] or [r, g, b, a]")
            if len(px) == 4:
                channels = 4
            out.append(tuple(_channel(v, y, x) for v in px))
        rows.append(out)

    if channels == 4:
        rows = [[px if len(px) == 4 else px + (255,) for px in row] for row in rows]
    return rows, channels


def encode_png(rows: list[list[tuple[int, ...]]], channels: int) -> bytes:
    """
    Inputs: rows (list[list[tuple[int, ...]]]) - from parse_matrix();
    channels (int) - 3 (RGB) or 4 (RGBA).
    Output: bytes - a complete 8-bit PNG file (filter 0, zlib level 9).
    """
    h, w = len(rows), len(rows[0])
    raw = b"".join(b"\x00" + bytes(v for px in row for v in px) for row in rows)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        """Inputs: tag (bytes, 4 chars); payload (bytes). Output: bytes - one PNG chunk."""
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    color_type = 6 if channels == 4 else 2
    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _encode_pillow(rows: list[list[tuple[int, ...]]], channels: int, ext: str) -> bytes:
    """
    Inputs: rows, channels - from parse_matrix(); ext (str) - ".bmp", ".jpg", ...
    Output: bytes - the image in that format, made with Pillow (JPEG and BMP
    drop alpha). Raises ImageMatrixError when Pillow is not installed.
    """
    try:
        from PIL import Image
    except ImportError:
        raise ImageMatrixError(f"{ext} files need Pillow, which is not installed; "
                               "use a .png file instead") from None
    h, w = len(rows), len(rows[0])
    mode = "RGBA" if channels == 4 else "RGB"
    img = Image.frombytes(mode, (w, h), bytes(v for row in rows for px in row for v in px))
    fmt = PILLOW_FORMATS[ext]
    if fmt in ("JPEG", "BMP") and mode == "RGBA":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def matrix_to_image_bytes(text: str, ext: str) -> bytes:
    """
    Inputs: text (str) - the matrix; ext (str) - target file extension (".png").
    Output: bytes - the image file content. Raises ImageMatrixError for a bad
    matrix or an unsupported extension.
    """
    ext = ext.lower()
    if ext not in IMAGE_EXTS:
        raise ImageMatrixError(f"'{ext or '(none)'}' is not an image type; "
                               f"use one of {', '.join(IMAGE_EXTS)}")
    rows, channels = parse_matrix(text)
    if ext in PNG_EXTS:
        return encode_png(rows, channels)
    return _encode_pillow(rows, channels, ext)


def safe_target(base: Path, rel: str) -> Path:
    """
    Inputs: base (Path) - folder the image must stay inside; rel (str) - path
    from the header. Output: Path - resolved target. Raises ValueError when it
    escapes base.
    """
    base = base.resolve()
    target = (base / rel).resolve()
    if base != target and base not in target.parents:
        raise ValueError(f"path escapes base dir: {rel}")
    return target


def _windows(text: str) -> list[str]:
    """
    Inputs: text (str) - a saved LLM reply. Output: list[str] - the content of
    each ``` / ~~~ window (the whole text as one window when there is none).
    Uses ReplyProtocol.extract_windows when the project is importable.
    """
    try:
        from local.reply_protocol import ReplyProtocol
        return ReplyProtocol.extract_windows(text) or [text]
    except Exception:
        found = re.findall(r"^[ \t]*(`{3,}|~{3,})[^\n]*\n(.*?)^[ \t]*\1[ \t]*$",
                           text, re.MULTILINE | re.DOTALL)
        return [body for _, body in found] or [text]


def main(argv: list[str] | None = None) -> int:
    """
    Inputs: argv (list[str]|None) - command-line arguments (see module docstring).
    Output: int - exit code: 0 when every image was written, 1 otherwise.
    Side effect: writes the image files and prints one line per image.
    """
    ap = argparse.ArgumentParser(description="Turn LLM [r,g,b] matrices into image files.")
    ap.add_argument("source", help="saved LLM reply, or a bare matrix file with --out")
    ap.add_argument("--base", default=".", help="folder the header paths are relative to")
    ap.add_argument("--out", help="write the bare matrix in SOURCE to this file")
    args = ap.parse_args(argv)

    text = Path(args.source).read_text(encoding="utf-8")
    if args.out:
        jobs = [(Path(args.out), text)]
    else:
        jobs = []
        for window in _windows(text):
            item = parse_image_window(window)
            if item:
                try:
                    jobs.append((safe_target(Path(args.base), item["path"]), item["body"]))
                except ValueError as e:
                    print(f"[Image] skipped: {e}")
        if not jobs:
            print("[Image] no '### This is a new img file:' window found")
            return 1

    ok = True
    for path, body in jobs:
        try:
            data = matrix_to_image_bytes(body, path.suffix)
        except ImageMatrixError as e:
            print(f"[Image] NOT written - {path}: {e}")
            ok = False
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        print(f"[Image] Wrote {path} ({len(data)} bytes)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
