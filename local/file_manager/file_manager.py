import os
import ast
import sys
from pathlib import Path
from importlib import metadata


class BaseFolderHelper:
    """Base class providing common folder and file utilities."""

    def __init__(self, root_path: str):
        self.root_path = os.path.abspath(root_path)

    def get_file_tree_structure(self) -> dict:
        """Return the folder structure as a nested dictionary."""

        def build_tree(current_path: str) -> dict:
            try:
                with os.scandir(current_path) as entries:
                    entries = sorted(entries, key=lambda e: e.name)
            except (PermissionError, FileNotFoundError, NotADirectoryError):
                return {}

            tree = {}

            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        tree[entry.name] = build_tree(entry.path)
                    else:
                        tree[entry.name] = None
                except OSError:
                    continue

            return tree

        root_name = os.path.basename(self.root_path) or self.root_path

        return {root_name: build_tree(self.root_path)}

    def print_file_tree_structure(self) -> None:
        """Print the visual folder structure starting from root_path."""

        tree = self.get_file_tree_structure()

        def print_tree(tree: dict, prefix: str = "") -> None:
            items = list(tree.items())

            for index, (name, children) in enumerate(items):
                is_last = index == len(items) - 1
                connector = "|___" if is_last else "---"

                print(f"{prefix}{connector}{name}")

                if children is not None:
                    extension = "    " if is_last else "|   "
                    print_tree(children, prefix + extension)

        for root_name, children in tree.items():
            print(root_name)
            print_tree(children)

    def find_routes(self, target_name: str) -> list[str]:
        """Return all full paths matching a file or directory name."""

        matches = []

        for root, dirs, files in os.walk(self.root_path):
            if target_name in dirs or target_name in files:
                matches.append(os.path.join(root, target_name))

        return matches

    def _find_python_files(self) -> list[str]:
        """Return Python file paths under root_path."""

        python_files = []

        for root, _, files in os.walk(self.root_path):
            for filename in files:
                if filename.endswith(".py"):
                    python_files.append(os.path.join(root, filename))

        return python_files

    def _find_local_modules(self) -> set[str]:
        """Find top-level module and package names inside root_path."""

        local_modules = set()

        for root, dirs, files in os.walk(self.root_path):
            if "__init__.py" in files:
                local_modules.add(os.path.basename(root))

            for filename in files:
                if filename.endswith(".py"):
                    local_modules.add(
                        os.path.splitext(filename)[0]
                    )

        return local_modules


class PyFolderHelper(BaseFolderHelper):
    """Folder utilities specialized for Python projects."""

    def find_requirements(
        self,
        filename: str = "requirements.txt",
        force: bool = False,
        fix_ver: bool = False,
    ) -> None:
        """
        Find third-party distributions imported by Python files.

        Args:
            filename: Output requirements filename.
            force: Overwrite an existing output file.
            fix_ver: Pin packages to installed versions.
        """

        output_path = os.path.abspath(filename)

        if os.path.exists(output_path) and not force:
            print(f"File already exists, not overwriting: {output_path}")
            return

        imported_modules = set()

        for path in self._find_python_files():
            try:
                with open(path, "r", encoding="utf-8") as file:
                    source = file.read()

                tree = ast.parse(source, filename=path)

            except (OSError, UnicodeDecodeError, SyntaxError):
                continue

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported_modules.add(alias.name.split(".")[0])

                elif isinstance(node, ast.ImportFrom):
                    if node.module and node.level == 0:
                        imported_modules.add(node.module.split(".")[0])

        local_modules = self._find_local_modules()
        stdlib = getattr(sys, "stdlib_module_names", set())
        import_to_distributions = metadata.packages_distributions()

        requirements = set()

        for module in imported_modules:
            if module in stdlib or module in local_modules:
                continue

            for distribution in import_to_distributions.get(module, []):
                requirements.add(distribution)

        requirements = sorted(requirements, key=str.lower)

        with open(output_path, "w", encoding="utf-8") as file:
            for package in requirements:
                if fix_ver:
                    try:
                        version = metadata.version(package)
                        file.write(f"{package}=={version}\n")
                    except metadata.PackageNotFoundError:
                        file.write(f"{package}\n")
                else:
                    file.write(f"{package}\n")

        print(
            f"Wrote {len(requirements)} packages to: {output_path}"
        )



    