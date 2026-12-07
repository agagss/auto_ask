"""
gui/history_view.py - the ⏪ Restore page of Cadence (gui/gui.py).

Opened from the "⏪ Restore" cell of a session row in 🤖 Session records. On the left,
every round of that session that changed files (local/file_history.py: one group per
LLM reply, plus every restore). Clicking a round shows, on the right, every script / text
file whose content at the end of that round differs from the file on disk now, as a
VS Code-style diff from the current file to that round: red lines are in the file now and
go, green lines come back. Files deleted since (restored = created again) and files that
did not exist then (restored = deleted) are shown too. Data files and images (.csv, .png
...) are never compared. Under the diff, ⏪ Restore asks first, then writes those files
back; the restore is itself a new round of the history, so it can be undone the same way.

build(lang) makes the page's components (call it inside the page column) and wire(...)
connects them; the texts are in TEXT (English / 中文).
"""
import difflib
import html
from pathlib import Path

import gradio as gr

from local.file_history import DELETED, NEW, FileHistory

# key -> {language code -> text}; {name} placeholders are filled by tr().
TEXT = {
    "cell": {"en": "⏪ Go to Restore Page", "zh": "⏪ 前往恢复页"},
    "col": {"en": "Restore", "zh": "恢复"},
    "heading": {"en": "### ⏪ Restore · {title}\n{started} · `{path}`",
                "zh": "### ⏪ 恢复 · {title}\n{started} · `{path}`"},
    "back": {"en": "← Back", "zh": "← 返回"},
    "rounds": {"en": "Rounds that changed files - click one to compare it with the files now.",
               "zh": "修改过文件的轮次 - 点击一轮，与现在的文件比较。"},
    "no_rounds": {"en": "This session has no round history (no file was changed, or it was "
                        "recorded before rounds were kept).",
                  "zh": "此会话没有轮次历史（没有修改过文件，或它是在保存轮次之前记录的）。"},
    "pick": {"en": "Click a round on the left.", "zh": "请点击左侧的一轮。"},
    "legend": {"en": "Round **{round}** (#{id}, {time}) compared with the files now: "
                     "<span class='fh-leg-del'>red</span> lines are in the file now and go, "
                     "<span class='fh-leg-add'>green</span> lines come back. Only script and "
                     "text files are compared.",
               "zh": "第 **{round}** 轮（#{id}，{time}）与现在的文件比较："
                     "<span class='fh-leg-del'>红色</span>的行现在在文件中、恢复后会被删除，"
                     "<span class='fh-leg-add'>绿色</span>的行会被恢复。只比较脚本和文本文件。"},
    "same": {"en": "Every script and text file is the same as at the end of this round: "
                   "nothing to restore.",
             "zh": "所有脚本和文本文件都与这一轮结束时相同：没有需要恢复的内容。"},
    "skipped": {"en": "Also different, but not compared or restored (not script / text): {names}",
                "zh": "以下文件也不同，但不会比较或恢复（不是脚本/文本文件）：{names}"},
    "st_modified": {"en": "modified", "zh": "已修改"},
    "st_deleted": {"en": "deleted since - Restore creates it again",
                   "zh": "之后被删除 - 恢复会重新创建它"},
    "st_new": {"en": "did not exist then - Restore deletes it",
               "zh": "当时还不存在 - 恢复会删除它"},
    "cut": {"en": "… {n} more line(s) not shown …", "zh": "… 还有 {n} 行未显示 …"},
    "btn": {"en": "⏪ Restore these files", "zh": "⏪ 恢复这些文件"},
    "ask": {"en": "Restore **{n}** file(s) to how they were at the end of round **{round}**? "
                  "Their current content is kept in the history (a new \"restore\" round), so "
                  "this can be undone.",
            "zh": "把 **{n}** 个文件恢复到第 **{round}** 轮结束时的样子？它们现在的内容会保存在历史中"
                  "（新的一个“恢复”轮次），所以可以撤销。"},
    "yes": {"en": "Confirm restore", "zh": "确认恢复"},
    "no": {"en": "Cancel", "zh": "取消"},
    "done": {"en": "⏪ Restored {n} file(s) to round {round}: {names}",
             "zh": "⏪ 已将 {n} 个文件恢复到第 {round} 轮：{names}"},
    "nothing": {"en": "Nothing to restore: the files already match that round.",
                "zh": "没有需要恢复的内容：文件已经与该轮一致。"},
    "busy": {"en": "⚠️ A run of this session is still going - stop it before restoring.",
             "zh": "⚠️ 此会话的运行仍在进行 - 请先停止再恢复。"},
    "failed": {"en": "⚠️ Restore failed: {exc}", "zh": "⚠️ 恢复失败：{exc}"},
    "refresh": {"en": "Refresh", "zh": "刷新"},
    "h_id": {"en": "#", "zh": "#"},
    "h_round": {"en": "Round", "zh": "轮次"},
    "h_time": {"en": "Time", "zh": "时间"},
    "h_what": {"en": "What", "zh": "内容"},
    "h_files": {"en": "Files", "zh": "文件数"},
}

DIFF_FILE_MAX_LINES = 1500     # diff lines shown per file
DIFF_CONTEXT = 3               # unchanged lines around a change

# The diff view: VS Code-like, colours that read in light and dark mode.
RESTORE_CSS = """
#fh-view .fh-file { margin: 10px 0 14px; border: 1px solid var(--border-color-primary);
  border-radius: 8px; overflow: hidden; }
#fh-view .fh-head { padding: 6px 10px; font-weight: 600; background: var(--background-fill-secondary);
  border-bottom: 1px solid var(--border-color-primary); }
#fh-view .fh-head .fh-st { font-weight: 400; opacity: .8; margin-left: 8px; }
#fh-view table.fh-diff { width: 100%; border-collapse: collapse; table-layout: fixed;
  font-family: ui-monospace, Menlo, Consolas, monospace; font-size: .86em; }
#fh-view table.fh-diff td { padding: 0 6px; white-space: pre-wrap; word-break: break-all;
  vertical-align: top; border: none; }
#fh-view td.fh-no { width: 3.6em; text-align: right; opacity: .55; user-select: none; }
#fh-view td.fh-sign { width: 1.2em; text-align: center; user-select: none; }
#fh-view tr.fh-add td { background: rgba(46, 160, 67, .18); }
#fh-view tr.fh-add td.fh-sign { color: #2ea043; font-weight: 700; }
#fh-view tr.fh-del td { background: rgba(248, 81, 73, .18); }
#fh-view tr.fh-del td.fh-sign { color: #f85149; font-weight: 700; }
#fh-view tr.fh-hunk td { background: rgba(56, 139, 253, .12); opacity: .85; }
#fh-view .fh-leg-add { background: rgba(46, 160, 67, .25); padding: 0 4px; border-radius: 3px; }
#fh-view .fh-leg-del { background: rgba(248, 81, 73, .25); padding: 0 4px; border-radius: 3px; }
#fh-view .fh-note { opacity: .8; margin: 6px 0; }
"""


def tr(lang: str | None, key: str, **kw) -> str:
    """
    Inputs: lang (str|None) - "en" or "zh"; key (str) - a TEXT key; kw - placeholder values.
    Output: str - the text in that language (English when missing; the key when unknown).
    """
    texts = TEXT.get(key)
    if texts is None:
        return key
    text = texts.get(lang or "en") or texts["en"]
    return text.format(**kw) if kw else text


def cell_texts() -> set[str]:
    """Inputs: none. Output: set[str] - the Restore cell's text in every language."""
    return set(TEXT["cell"].values())


def headers(lang: str) -> list[str]:
    """Inputs: lang (str). Output: list[str] - the round table's column headers."""
    return [tr(lang, k) for k in ("h_id", "h_round", "h_time", "h_what", "h_files")]


def group_rows(history: FileHistory) -> list[list]:
    """
    Inputs: history (FileHistory) - a session's file history.
    Output: list[list] - one row per round group, newest first: [id, round ("-" for a
    restore), time (date and clock), label, number of files].
    """
    rows = []
    for g in reversed(history.group_list()):
        rows.append([g["id"], "-" if g["round"] is None else g["round"],
                     str(g["time"]).replace("T", " "), g["label"], g["files"]])
    return rows


def _row(cls: str, old_no, new_no, sign: str, text: str) -> str:
    """
    Inputs: cls (str) - "fh-add", "fh-del", "fh-ctx" or "fh-hunk"; old_no, new_no - line
    numbers (or ""); sign (str) - "+", "-" or " "; text (str) - the line.
    Output: str - one <tr> of the diff table, the text HTML-escaped.
    """
    return (f'<tr class="{cls}"><td class="fh-no">{old_no}</td><td class="fh-no">{new_no}'
            f'</td><td class="fh-sign">{sign}</td><td>{html.escape(text)}</td></tr>')


def diff_rows(current: str | None, target: str | None, lang: str) -> str:
    """
    Inputs: current (str|None) - the file now (None = it does not exist); target
    (str|None) - the file at the end of the round (None = it did not exist); lang (str).
    Output: str - the <tr> rows of a unified diff from current to target: removed lines
    red ("-", with the current line number), added lines green ("+", with the restored
    line number), DIFF_CONTEXT unchanged lines around each change, a blue row per hunk;
    at most DIFF_FILE_MAX_LINES rows, then a note.
    """
    a = (current or "").splitlines()
    b = (target or "").splitlines()
    rows, shown, total = [], 0, 0
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for group in matcher.get_grouped_opcodes(DIFF_CONTEXT):
        first, last = group[0], group[-1]
        head = (f"@@ -{first[1] + 1},{last[2] - first[1]} "
                f"+{first[3] + 1},{last[4] - first[3]} @@")
        lines = [("fh-hunk", "", "", "", head)]
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines += [("fh-ctx", i + 1, j1 + (i - i1) + 1, " ", a[i]) for i in range(i1, i2)]
                continue
            if tag in ("replace", "delete"):
                lines += [("fh-del", i + 1, "", "-", a[i]) for i in range(i1, i2)]
            if tag in ("replace", "insert"):
                lines += [("fh-add", "", j + 1, "+", b[j]) for j in range(j1, j2)]
        for line in lines:
            total += 1
            if shown < DIFF_FILE_MAX_LINES:
                rows.append(_row(*line))
                shown += 1
    if total > shown:
        rows.append(_row("fh-hunk", "", "", "", tr(lang, "cut", n=total - shown)))
    return "".join(rows)


def diff_html(group: dict | None, items: list[dict], skipped: list[str], lang: str) -> str:
    """
    Inputs: group (dict|None) - the picked group (FileHistory.group_list entry); items,
    skipped - FileHistory.compare(); lang (str).
    Output: str - the right side of the page: the legend, one diff box per file (path,
    what Restore does with it, the diff rows), the files that differ but are never
    compared, or the "nothing to restore" note.
    """
    if group is None:
        return f'<div id="fh-view"><p class="fh-note">{html.escape(tr(lang, "pick"))}</p></div>'
    shown_round = "-" if group.get("round") is None else group["round"]
    legend = tr(lang, "legend", round=shown_round, id=group["id"],
                time=str(group.get("time", "")).replace("T", " "))
    legend = legend.replace("**", "")        # plain HTML here, no Markdown
    parts = [f'<div id="fh-view"><p class="fh-note">{legend}</p>']
    if not items:
        parts.append(f'<p class="fh-note">{html.escape(tr(lang, "same"))}</p>')
    for it in items:
        status = {NEW: "st_new", DELETED: "st_deleted"}.get(it["status"], "st_modified")
        parts.append(f'<div class="fh-file"><div class="fh-head">{html.escape(it["rel"])}'
                     f'<span class="fh-st">{html.escape(tr(lang, status))}</span></div>'
                     f'<table class="fh-diff">{diff_rows(it["current"], it["target"], lang)}'
                     f'</table></div>')
    if skipped:
        parts.append(f'<p class="fh-note">{html.escape(tr(lang, "skipped", names=", ".join(skipped)))}</p>')
    parts.append("</div>")
    return "".join(parts)


def build(lang: str) -> dict:
    """
    Inputs: lang (str) - the start language.
    Output: dict - the page's components (call inside the page's column): "back",
    "title", "note", "table", "view", "btn", "ask_row", "ask", "yes", "no", "status",
    "refresh", and the states "session" (the session dict) and "group" (picked id).
    """
    ui = {}
    # A hidden block whose <style> applies to the whole page (as gui.py's #console-css).
    gr.HTML(f"<style>#fh-css {{ display: none !important; }}{RESTORE_CSS}</style>",
            elem_id="fh-css")
    with gr.Row():
        ui["back"] = gr.Button(tr(lang, "back"), size="sm", scale=0)
        ui["refresh"] = gr.Button(tr(lang, "refresh"), size="sm", scale=0)
    ui["title"] = gr.Markdown("")
    with gr.Row(equal_height=False):
        with gr.Column(scale=2, min_width=280):
            ui["note"] = gr.Markdown(tr(lang, "rounds"))
            ui["table"] = gr.Dataframe(headers=headers(lang),
                                       datatype=["number", "str", "str", "str", "number"],
                                       value=[], interactive=False, wrap=True)
        with gr.Column(scale=5):
            ui["view"] = gr.HTML(diff_html(None, [], [], lang))
            ui["btn"] = gr.Button(tr(lang, "btn"), variant="stop", visible=False)
            with gr.Row(visible=False) as ask_row:
                ui["ask"] = gr.Markdown("")
                ui["yes"] = gr.Button(tr(lang, "yes"), variant="stop", size="sm", scale=0,
                                      min_width=130)
                ui["no"] = gr.Button(tr(lang, "no"), size="sm", scale=0, min_width=90)
            ui["ask_row"] = ask_row
            ui["status"] = gr.Markdown("")
    ui["session"] = gr.State(None)
    ui["group"] = gr.State(None)
    return ui


def wire(ui: dict, *, hist_df, sessions_state, llm_state, lang_in, page_outputs, show_page,
         back_outputs, go_back, restore_col: int, busy, fmt_time) -> None:
    """
    Inputs: ui (dict) - build()'s components; hist_df - the records table; sessions_state
    - its listed sessions; llm_state - the LLM whose records are listed; lang_in - the
    language picker; page_outputs (list) - the centre
    pages; show_page (callable) - () -> page updates showing the Restore page; back_outputs
    (list), go_back (callable(llm, lang)) - what ← Back updates and how (the records list
    of that LLM);
    restore_col (int) - the records table's Restore column; busy (callable(Path) -> bool) -
    True while a run of that session folder is going; fmt_time (callable) - the GUI's time
    format.
    Output: None. Clicking a row's Restore cell opens the page for that session; clicking
    a round shows its diff; ⏪ Restore asks, Confirm restores (FileHistory.restore_group)
    and re-draws the page. The page is re-labelled when the language changes.
    """
    view_out = [ui["view"], ui["btn"], ui["ask_row"], ui["group"]]

    def picked(session: dict | None, group_id, lang: str):
        """
        Inputs: session (dict|None); group_id (int|None) - the round picked; lang (str).
        Output: (view html, Restore button, confirm row, picked id) for that round.
        """
        if not session or group_id is None:
            return diff_html(None, [], [], lang), gr.update(visible=False), \
                gr.update(visible=False), None
        history = FileHistory(session["dir"])
        group = next((g for g in history.group_list() if g["id"] == group_id), None)
        if group is None:
            return diff_html(None, [], [], lang), gr.update(visible=False), \
                gr.update(visible=False), None
        items, skipped = history.compare(group_id)
        return (diff_html(group, items, skipped, lang),
                gr.update(visible=bool(items), value=tr(lang, "btn")),
                gr.update(visible=False), group_id)

    def page_state(session: dict | None, group_id, lang: str):
        """
        Inputs: session (dict|None); group_id (int|None); lang (str).
        Output: (title, note, table rows, *picked(...)) - the whole page re-read from disk.
        """
        if not session:
            return ("", tr(lang, "rounds"), [], *picked(None, None, lang))
        history = FileHistory(session["dir"])
        rows = group_rows(history)
        if group_id is None and rows:
            group_id = rows[0][0]
        title = tr(lang, "heading", title=session.get("title", ""),
                   started=fmt_time(session.get("time", "")), path=session.get("dir", ""))
        note = tr(lang, "rounds") if rows else tr(lang, "no_rounds")
        return (title, note, rows, *picked(session, group_id, lang))

    page_out = [ui["title"], ui["note"], ui["table"], *view_out]

    def open_page(sessions, lang, evt: gr.SelectData):
        """
        Inputs: sessions (list[dict]) - the records listed; lang (str); evt - the clicked
        cell of the records table.
        Output: page updates, the session, the page (page_state) and a cleared status -
        only for a click on the Restore cell of a chat row; any other click changes
        nothing here (the records page handles it).
        """
        none = (*[gr.update()] * (len(page_outputs) + 1 + len(page_out) + 1),)
        col = evt.index[1] if isinstance(evt.index, (list, tuple)) and len(evt.index) > 1 else -1
        if col != restore_col and getattr(evt, "value", None) not in cell_texts():
            return none
        row = getattr(evt, "row_value", None)
        session = None
        if row and len(row) >= 5:               # the row's session key, "<title>/<session>"
            session = next((s for s in sessions or []
                            if s.get("key", Path(s["dir"]).name) == row[4]), None)
        if session is None or session.get("kind") == "sync":
            return none
        return (*show_page(), session, *page_state(session, None, lang), "")

    hist_df.select(open_page, inputs=[sessions_state, lang_in],
                   outputs=page_outputs + [ui["session"]] + page_out + [ui["status"]])

    def pick(session, lang, evt: gr.SelectData):
        """
        Inputs: session (dict|None); lang (str); evt - the clicked cell of the round table.
        Output: picked() for that row's round, and a cleared status.
        """
        row = getattr(evt, "row_value", None)
        try:
            group_id = int(row[0]) if row else None
        except (TypeError, ValueError):
            group_id = None
        return (*picked(session, group_id, lang), "")

    ui["table"].select(pick, inputs=[ui["session"], lang_in], outputs=view_out + [ui["status"]])
    ui["refresh"].click(lambda s, g, lang: (*page_state(s, g, lang), ""),
                        inputs=[ui["session"], ui["group"], lang_in],
                        outputs=page_out + [ui["status"]])
    ui["back"].click(go_back, inputs=[llm_state, lang_in], outputs=back_outputs)

    def ask(session, group_id, lang):
        """
        Inputs: session (dict|None); group_id (int|None); lang (str).
        Output: (confirm row, its question, status) - asks before restoring; a warning
        instead when a run of this session is going or nothing differs.
        """
        if not session or group_id is None:
            return gr.update(visible=False), "", ""
        if busy(Path(session["dir"]).resolve()):
            return gr.update(visible=False), "", tr(lang, "busy")
        history = FileHistory(session["dir"])
        items, _ = history.compare(group_id)
        if not items:
            return gr.update(visible=False), "", tr(lang, "nothing")
        group = next((g for g in history.group_list() if g["id"] == group_id), {})
        shown = "-" if group.get("round") is None else group.get("round")
        return gr.update(visible=True), tr(lang, "ask", n=len(items), round=shown), ""

    ui["btn"].click(ask, inputs=[ui["session"], ui["group"], lang_in],
                    outputs=[ui["ask_row"], ui["ask"], ui["status"]])
    ui["no"].click(lambda: gr.update(visible=False), outputs=ui["ask_row"])

    def confirm(session, group_id, lang):
        """
        Inputs: session (dict|None); group_id (int|None); lang (str).
        Output: the page re-drawn (page_state, the same round picked) and the result.
        Restores the round's script / text files (FileHistory.restore_group); refused
        while a run of this session is going.
        """
        if not session or group_id is None:
            return (*page_state(session, group_id, lang), "")
        if busy(Path(session["dir"]).resolve()):
            return (*page_state(session, group_id, lang), tr(lang, "busy"))
        history = FileHistory(session["dir"])
        group = next((g for g in history.group_list() if g["id"] == group_id), {})
        shown = "-" if group.get("round") is None else group.get("round")
        try:
            done = history.restore_group(group_id)
        except Exception as exc:
            return (*page_state(session, group_id, lang), tr(lang, "failed", exc=exc))
        message = (tr(lang, "done", n=len(done), round=shown, names=", ".join(done))
                   if done else tr(lang, "nothing"))
        return (*page_state(session, group_id, lang), message)

    ui["yes"].click(confirm, inputs=[ui["session"], ui["group"], lang_in],
                    outputs=page_out + [ui["status"]])

    def relabel(lang, session, group_id):
        """
        Inputs: lang (str) - the new language; session, group_id - what the page shows.
        Output: the buttons re-labelled and the page re-drawn in that language (the
        Restore button gets its label from picked()).
        """
        return (gr.update(value=tr(lang, "back")), gr.update(value=tr(lang, "refresh")),
                gr.update(value=tr(lang, "yes")), gr.update(value=tr(lang, "no")),
                *page_state(session, group_id, lang))

    lang_in.change(relabel, inputs=[lang_in, ui["session"], ui["group"]],
                   outputs=[ui["back"], ui["refresh"], ui["yes"], ui["no"]] + page_out)
