# gui/fonts/ - your own fonts for Agent Console

Drop font files here (subfolders are fine): `.woff2`, `.woff`, `.ttf` or `.otf`.
Open **⚙️ Settings** (top right) and they show up in **Font style** as `📁 <name>`.
Your choice is saved in `gui/settings.json`.

- **How files are grouped into one font:** by file name. `Inter-Regular.ttf`,
  `Inter-Bold.ttf` and `Inter-Italic.ttf` all become **Inter**. Bold and italic text
  then use the matching file.
- **Variable fonts** (`Inter[opsz,wght].ttf`, `NotoSansSC-VariableFont_wght.ttf`): one
  file covers every weight.
- **`.woff2` is the smallest format.** Chinese fonts are often 10-20 MB as `.ttf`. The
  browser downloads a font once and then keeps it in its cache.
- **`.ttc` collections don't work.** Browsers can't load them, so use the single `.ttf`
  or `.otf` files instead.
- **Restart after adding the folder for the first time.** Agent Console serves this
  folder to the page through `launch(allowed_paths=...)`. Files added to it later need no
  restart: they appear the next time you open Settings.
- **Chinese text always displays.** If the font you pick has no Chinese letters, the
  system's Chinese font is used for them.

## Where to get good free fonts

Always check the licence of each font. Most fonts below use the SIL Open Font License
(OFL), which allows free use, also commercial.

### Download sites
| Site | What it is |
|---|---|
| [Google Fonts](https://fonts.google.com) | 1,500+ open-source families. "Get font" → "Download all" gives the `.ttf` files. |
| [Fontsource](https://fontsource.org) | Every Google font plus other open fonts, as `.woff2`. |
| [Font Squirrel](https://www.fontsquirrel.com) | Fonts checked as free for commercial use. Its Webfont Generator converts and subsets fonts to `.woff2`. |
| [The League of Moveable Type](https://www.theleagueofmoveabletype.com) | A small set of hand-made open-source display fonts. |
| [Velvetyne](https://velvetyne.fr) | Expressive open-source fonts, mostly for headings. |

### Easy-to-read interface fonts
- **Inter**: very clean, made for screens. https://github.com/rsms/inter
- **Atkinson Hyperlegible**: made so that letters are hard to mix up. On Google Fonts.
- **IBM Plex Sans / Serif / Mono**: one matching family in three styles. https://github.com/IBM/plex
- **Source Sans 3 / Source Serif 4**: Adobe's open fonts. On Google Fonts.
- **Nunito**: rounded and friendly. On Google Fonts.

### Fonts for reading long text (serif)
- **Literata**: designed for e-books. On Google Fonts.
- **Lora**, **Merriweather** and **EB Garamond**: on Google Fonts.

### Code / log fonts (monospace)
- **JetBrains Mono**: https://github.com/JetBrains/JetBrainsMono
- **Fira Code**: has ligatures for `->` and `!=`. https://github.com/tonsky/FiraCode
- **Maple Mono**: rounded, with a CJK version. https://github.com/subframe7536/maple-font
- **Sarasa Gothic (更纱黑体)**: a monospace font where Chinese and Latin letters line up.
  https://github.com/be5invis/Sarasa-Gothic

### Chinese fonts (中文字体)
- **霞鹜文楷 LXGW WenKai**: a soft, handwritten-style kai font. Very nice for reading.
  https://github.com/lxgw/LxgwWenKai
- **思源黑体 / 思源宋体 (Source Han Sans / Serif)**: complete sans and serif families.
  https://github.com/adobe-fonts/source-han-sans and
  https://github.com/adobe-fonts/source-han-serif
- **Noto Sans SC / Noto Serif SC**: the same design as Source Han. On Google Fonts.
  Variable `.ttf` files are available there.
- **得意黑 Smiley Sans**: a bold, slanted font for headings. https://github.com/atelier-anchor/smiley-sans
- **猫啃网 (maoken.com)**: a list of Chinese fonts that are free for commercial use.
  Check each font's licence there.
