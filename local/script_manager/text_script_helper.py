from .base_script_helper import BaseScriptHelper, CodeUnit


class TextScriptHelper(BaseScriptHelper):
    """
    Plain text (.txt). A text file has no sections: it is always edited as a
    whole file, so this helper reports no declarations. Registering it makes .txt
    a known file type for every agent:
      * helper_for("notes.txt") works instead of raising "unsupported file type";
      * an extra-file request for "notes" also finds notes.txt;
      * the structure tree of a .txt file is empty, so a %%% edit of one is
        reported back as "no declaration at this path" (the LLM is told to send
        the whole file);
      * there is no syntax check (no _get_parser).
    """

    language = "text"
    extensions = (".txt",)

    def definitions(self, script: str) -> list[CodeUnit]:
        """
        Inputs: script (str) - the file's text.
        Output: list[CodeUnit] - always [] (no sections).
        """
        return []
