from pathlib import Path

from .base_script_helper import BaseScriptHelper, CodeUnit
from .c_script_helper import CScriptHelper
from .cpp_script_helper import CppScriptHelper
from .csharp_script_helper import CSharpScriptHelper
from .go_script_helper import GoScriptHelper
from .java_script_helper import JavaScriptHelper
from .js_script_helper import JsScriptHelper
from .python_script_helper import PythonScriptHelper
from .rust_script_helper import RustScriptHelper
from .text_script_helper import TextScriptHelper
from .gdscript_script_helper import GDScriptScriptHelper
from .lean_script_helper import LeanScriptHelper


class ScriptRegistry:
    """
    One entry point for every supported language (code parsed with
    tree-sitter): Python, C, C++, JavaScript, Java, Go, Rust, C#, plus plain
    text (.txt, no sections: TextScriptHelper).

    It picks the right helper from a file's extension (or an explicit
    language name) and offers the same operations for all of them:

        sm = ScriptRegistry()
        sm.language_of("src/main.cpp")                    # "cpp"
        sm.split_file_units("lib.rs")                     # level-1 CodeUnits
        sm.list_definitions("lib.rs")                     # all, any depth
        sm.find_symbols("lib.rs", ["parse", "Parser"])    # {sym: [CodeUnit]}
        sm.missing_symbols("lib.rs", ["parse", "nope"])   # ["nope"]
        sm.add_line_indexs(code)

    Extra languages can be added with register().
    Requires: pip install tree-sitter tree-sitter-python tree-sitter-c
    tree-sitter-cpp tree-sitter-javascript tree-sitter-java tree-sitter-go
    tree-sitter-rust tree-sitter-c-sharp  (each grammar loads lazily).
    """

    LANGUAGE_ALIASES = {
        "py": "python", "python3": "python",
        "c++": "cpp", "cc": "cpp", "cxx": "cpp", "cuda": "cpp",
        "js": "javascript", "jsx": "javascript", "node": "javascript",
        "golang": "go",
        "rs": "rust",
        "c#": "csharp", "cs": "csharp", "c-sharp": "csharp",
        "txt": "text", "plain text": "text",
    }

    def __init__(self):
        """
        Inputs: none.
        Output: None. Registers the built-in helpers.
        """
        self._by_lang: dict[str, BaseScriptHelper] = {}
        self._by_ext: dict[str, BaseScriptHelper] = {}
        self._warned: set[str] = set()

        for helper in (
            PythonScriptHelper(),
            CScriptHelper(),
            CppScriptHelper(),
            JsScriptHelper(),
            JavaScriptHelper(),
            GoScriptHelper(),
            RustScriptHelper(),
            CSharpScriptHelper(),
            TextScriptHelper(),
            GDScriptScriptHelper(),
            LeanScriptHelper()
        ):
            self.register(helper)

    # ---- registry --------------------------------------------------------

    def register(
        self,
        helper: BaseScriptHelper,
        extensions: tuple | list | None = None,
    ) -> None:
        """
        Inputs: helper (BaseScriptHelper) - a helper with `language`;
        extensions (iterable[str]|None) - overrides helper.extensions.
        Output: None. Makes the helper available by language and extension.
        """
        self._by_lang[helper.language] = helper

        for ext in extensions or helper.extensions:
            self._by_ext[ext.lower()] = helper

    @property
    def languages(self) -> list[str]:
        """
        Inputs: none.
        Output: list[str] - names of all registered languages.
        """
        return sorted(self._by_lang)

    def known_extensions(self) -> list[str]:
        """
        Inputs: none.
        Output: list[str] - every registered file extension (with dot).
        """
        return sorted(self._by_ext)

    def language_of(self, filename: str | Path) -> str | None:
        """
        Inputs: filename (str|Path).
        Output: str|None - language name for its extension, or None if the
        extension isn't registered.
        """
        helper = self._by_ext.get(Path(filename).suffix.lower())
        return helper.language if helper else None

    def helper_for(
        self,
        filename: str | Path | None = None,
        language: str | None = None,
    ) -> BaseScriptHelper:
        """
        Inputs: filename (str|Path|None); language (str|None) - takes
        priority; aliases like "c++", "rs", "c#", "txt" are accepted.
        Output: BaseScriptHelper for that language. Raises ValueError if
        none is registered.
        """
        if language:
            key = language.lower()
            key = self.LANGUAGE_ALIASES.get(key, key)
            helper = self._by_lang.get(key)
            if helper:
                return helper
            raise ValueError(f"unsupported language: {language!r}")

        if filename is not None:
            helper = self._by_ext.get(Path(filename).suffix.lower())
            if helper:
                return helper
            raise ValueError(f"unsupported file type: {str(filename)!r}")

        raise ValueError("give a filename or a language")

    # ---- splitting -------------------------------------------------------

    def definitions(
        self,
        script: str,
        language: str | None = None,
        filename: str | Path | None = None,
    ) -> list[CodeUnit]:
        """
        Inputs: script (str); language (str|None) or filename (str|Path|None)
        to choose the helper.
        Output: list[CodeUnit] - every declaration at any depth.
        """
        return self.helper_for(filename, language).definitions(script)

    def split_units(
        self,
        script: str,
        language: str | None = None,
        filename: str | Path | None = None,
    ) -> list[CodeUnit]:
        """
        Inputs: script (str); language (str|None) or filename (str|Path|None).
        Output: list[CodeUnit] - level-1 units of the script.
        """
        return self.helper_for(filename, language).split_units(script)

    def split(
        self,
        script: str,
        language: str | None = None,
        filename: str | Path | None = None,
    ) -> list[str]:
        """
        Inputs: script (str); language (str|None) or filename (str|Path|None).
        Output: list[str] - the text of each level-1 unit.
        """
        return self.helper_for(filename, language).split(script)

    def split_file_units(self, filename: str | Path) -> list[CodeUnit]:
        """
        Inputs: filename (str|Path) - a supported source file.
        Output: list[CodeUnit] - its level-1 units.
        """
        text = Path(filename).read_text(encoding="utf-8", errors="replace")
        return self.split_units(text, filename=filename)

    def list_definitions(self, filename: str | Path) -> list[CodeUnit]:
        """
        Inputs: filename (str|Path) - a supported source file.
        Output: list[CodeUnit] - every declaration in it at any depth.
        """
        text = Path(filename).read_text(encoding="utf-8", errors="replace")
        return self.definitions(text, filename=filename)

    def split_files(self, filenames: list[str]) -> dict[str, list[str]]:
        """
        Inputs: filenames (list[str]) - files of any mix of supported
        languages.
        Output: dict[str, list[str]] - {filename: level-1 unit texts}.
        """
        return {
            f: [u.text for u in self.split_file_units(f)]
            for f in filenames
        }

    @staticmethod
    def add_line_indexs(script: str) -> str:
        """
        Inputs: script (str) - source text of any language.
        Output: str - the text with a 1-based "N: " before every line.
        """
        return BaseScriptHelper.add_line_indexs(script)

    # ---- symbols ---------------------------------------------------------

    def find_symbols(
        self,
        filename: str | Path,
        symbols: list[str],
    ) -> dict[str, list[CodeUnit]]:
        """
        Inputs: filename (str|Path); symbols (list[str]) - names such as
        "parse", "Parser" or qualified "Parser.parse" / "Parser::parse".
        Output: dict[str, list[CodeUnit]] - for each symbol, every
        declaration at any depth whose qualified name equals it or ends
        with ".<symbol>" (so "parse" finds the method Parser.parse). An
        empty list means the symbol is not defined in the file.
        """
        defs = self.list_definitions(filename)
        found: dict[str, list[CodeUnit]] = {}

        for sym in symbols:
            key = sym.replace("::", ".")
            found[sym] = [
                d for d in defs
                if d.qualname == key or d.qualname.endswith("." + key)
            ]

        return found

    def missing_symbols(
        self,
        filename: str | Path,
        symbols: list[str],
    ) -> list[str]:
        """
        Inputs: filename (str|Path); symbols (list[str]).
        Output: list[str] - symbols the file does not define. Files of an
        unsupported type, or whose grammar package isn't installed (a
        warning is printed once), can't be verified: [] is returned. An
        unreadable file returns all symbols.
        """
        if not symbols:
            return []

        helper = self._by_ext.get(Path(filename).suffix.lower())
        if helper is None:
            return []

        try:
            found = self.find_symbols(filename, symbols)
            return [s for s in symbols if not found.get(s)]

        except ImportError as e:
            if helper.language not in self._warned:
                self._warned.add(helper.language)
                print(f"[ScriptRegistry] cannot verify {helper.language} files: {e}")
            return []

        except OSError:
            return list(symbols)

