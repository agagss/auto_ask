from typing import Any, Optional
from pylatexenc.latexwalker import (
    LatexWalker,
    LatexNode,
    LatexGroupNode,
    LatexEnvironmentNode,
    LatexMacroNode,
    LatexCharsNode,
)
import re


class LatexHelper:

    SECTION_LEVELS = {
        "part": 0,
        "chapter": 1,
        "section": 2,
        "subsection": 3,
        "subsubsection": 4,
        "paragraph": 5,
        "subparagraph": 6,
    }

    SKIP_ENVIRONMENTS = {
        "center", "tabular", "tabular*", "array", "itemize", "enumerate",
        "description", "figure", "table", "minipage", "equation", "equation*",
        "align", "align*", "gather", "gather*", "multline", "multline*",
        "eqnarray", "displaymath", "verbatim", "lstlisting", "tikzpicture",
    }

    def __init__(self, tex_source: str = ""):
        self.tex_source = tex_source or ""


    def _get_optional_title(self, node, source: str) -> str:
        """Extract an optional [title] following a LaTeX command or environment."""
        if isinstance(node, LatexEnvironmentNode):
            start = node.pos + len(r"\begin{" + node.environmentname + "}")
        else:
            start = node.pos + len("\\" + node.macroname)

        match = re.match(r"\s*\[([^\]]*)\]", source[start:])
        return match.group(1).strip() if match else ""

    def _tree_to_string(self, node, prefix=""):
        result = f"{prefix}|_ {node['title']}\n"
        for child in node.get("children", []):
            result += self._tree_to_string(child, prefix + "  ")
        return result
    
    def build_cascade_structure(
        self,
        tex_source: str = "",
        include_content: bool = False,
        return_type: str = "tree",
    ) -> Any:
        # Parse LaTeX and build a hierarchical document structure.
        """
        Args:
            tex_source: LaTeX source; uses self.tex_source if empty.
            include_content: Include textual content within structural nodes.
            return_type: "tree" returns a formatted tree string;
                        "dict" returns a dictionary keyed by node IDs;
                        "nested" returns the root node dict with nested
                        "children" (use with find_node).
        Returns:
            A formatted tree string, a flat dictionary, or the nested root.

        Every structural node also carries its source position:
            name      macro / environment name ("section", "proof", ...)
            start     char offset of the node's first character
            end       char offset just past its last character
            head_end  char offset where \\section{..} / \\begin{..} ends
        The root's "end" is the offset where text can be appended at
        document level (just before \\end{document}).
        """

        # Step 1: Select the LaTeX source.
        source = tex_source or self.tex_source

        # Step 2: Validate the requested output format.
        if return_type not in {"tree", "dict", "nested"}:
            raise ValueError(
                "return_type must be 'tree', 'dict' or 'nested'"
            )

        # Step 3: Parse the LaTeX source into nodes using pylatexenc.
        walker = LatexWalker(source)
        nodes, _, _ = walker.get_latex_nodes()
        # Start processing only from \begin{document}.
        doc = next(
            (node for node in nodes
            if isinstance(node, LatexEnvironmentNode)
            and node.environmentname == "document"),
            None,
        )
        nodes = doc.nodelist if doc is not None else []

        # Offset where document-level content ends (before \end{document}).
        body_end = len(source)
        if doc is not None:
            body_end = source.rfind(r"\end{document}", doc.pos, doc.pos + doc.len)
            if body_end < 0:
                body_end = doc.pos + doc.len

        # Step 4: Initialize the root node of the document tree.
        root = {
            "id": "root",
            "type": "root",
            "title": "document",
            "level": -1,
            "children": [],
        }

        # Step 5: Initialize the hierarchy stack and node ID counter.
        stack = [root]
        node_counter = 0

        # Step 6: Recursively extract readable text from LaTeX nodes.
        def extract_text(node: LatexNode) -> str:
            """Extract readable text from a LaTeX node."""

            # Extract literal text characters.
            if isinstance(node, LatexCharsNode):
                return node.chars

            # Extract and concatenate the contents of a group.
            if isinstance(node, LatexGroupNode):
                return "".join(
                    extract_text(child)
                    for child in (node.nodelist or [])
                )

            # Extract arguments from LaTeX commands.
            if isinstance(node, LatexMacroNode):
                if node.nodeargd and node.nodeargd.argnlist:
                    return "".join(
                        extract_text(arg)
                        for arg in node.nodeargd.argnlist
                        if arg is not None
                    )
                return ""

            # Extract the contents of a LaTeX environment.
            if isinstance(node, LatexEnvironmentNode):
                return "".join(
                    extract_text(child)
                    for child in (node.nodelist or [])
                )

            # Handle other nodes that expose a nodelist.
            if hasattr(node, "nodelist"):
                return "".join(
                    extract_text(child)
                    for child in (node.nodelist or [])
                )

            # Return an empty string for unsupported node types.
            return ""

        # Step 7: Extract the first meaningful argument of a macro.
        def get_argument_text(node: LatexMacroNode) -> str:
            """Extract the first meaningful argument of a macro."""

            # Check whether the macro has parsed arguments.
            if not node.nodeargd or not node.nodeargd.argnlist:
                return ""

            # Return the first non-empty argument.
            for arg in node.nodeargd.argnlist:
                if arg is not None:
                    text = extract_text(arg).strip()
                    if text:
                        return text

            # Return an empty string if no argument contains text.
            return ""

        # Step 8: Create a structural node and assign a unique ID.
        def make_node(
            node_type: str,
            title: str,
            level: int,
            content: Optional[str] = None,
            name: Optional[str] = None,
            start: Optional[int] = None,
            end: Optional[int] = None,
            head_end: Optional[int] = None,
        ) -> dict:
            """Create a node for the document hierarchy."""

            # Increment the counter to ensure unique node IDs.
            nonlocal node_counter
            node_counter += 1

            # Initialize the node's structural information.
            result = {
                "id": f"node_{node_counter}",
                "type": node_type,
                "title": title,
                "level": level,
                "name": name,          # macro / environment name
                "start": start,        # source span of the node
                "end": end,
                "head_end": head_end,  # end of \section{..} / \begin{..}
                "children": [],
            }

            # Include extracted content only when requested.
            if include_content and content is not None:
                result["content"] = content

            # Return the newly created node.
            return result

        # Step 9: Recursively traverse parsed nodes and build the hierarchy.
        def visit(nodes_to_visit):
            """Process LaTeX nodes and construct the document tree."""

            # Process each parsed node in document order.
            for node in nodes_to_visit:

                # Step 9.1: Handle LaTeX commands such as \section and \subsection.
                if isinstance(node, LatexMacroNode):
                    macro_name = node.macroname

                    # Identify structural sectioning commands.
                    if macro_name in self.SECTION_LEVELS:

                        # Determine the section's hierarchy level.
                        level = self.SECTION_LEVELS[macro_name]

                        # Extract the mandatory section title.
                        title = get_argument_text(node)

                        # Extract an optional [short title], if present.
                        optional_title = self._get_optional_title(
                            node, source
                        )

                        # Pop completed sections at the same or deeper level;
                        # a popped section ends where this one begins.
                        while (
                            len(stack) > 1
                            and stack[-1]["level"] >= level
                        ):
                            closed = stack.pop()
                            if closed["type"] == "section":
                                closed["end"] = node.pos

                        # Create a section node with its title and content.
                        section = make_node(
                            node_type="section",
                            title=f"[{macro_name}, {title}]" if title else macro_name,
                            level=level,
                            name=macro_name,
                            start=node.pos,
                            head_end=node.pos + node.len,
                            content=(
                                optional_title
                                if optional_title
                                else title
                            ),
                        )

                        # Attach the section to its parent node.
                        stack[-1]["children"].append(section)

                        # Push the new section to establish its child hierarchy.
                        stack.append(section)

                    # Step 9.2: Handle non-section macros when content is enabled.
                    elif include_content:

                        # Extract readable text from the macro.
                        text = extract_text(node).strip()

                        # Create a content node if text exists.
                        if text:
                            content_node = make_node(
                                node_type="content",
                                title=macro_name,
                                level=stack[-1]["level"] + 1,
                                content=text,
                            )

                            # Attach the content node to the current parent.
                            stack[-1]["children"].append(content_node)

                # Step 9.3: Handle environments such as document, theorem, and proof.
                elif isinstance(node, LatexEnvironmentNode):
                    # Retrieve the environment's name.
                    env_name = node.environmentname

                    # Layout/math environments get no tree node; their
                    # contents are still searched for nested structure.
                    if env_name in self.SKIP_ENVIRONMENTS:
                        visit(node.nodelist or [])
                        continue

                    # Extract an optional [environment title], if present.
                    optional_title = self._get_optional_title(
                        node, source
                    )

                    # Create the environment node.
                    env_node = make_node(
                        node_type="environment",
                        title=f"[{env_name}, {optional_title}]" if optional_title else env_name,
                        level=stack[-1]["level"] + 1,
                        name=env_name,
                        start=node.pos,
                        end=node.pos + node.len,
                        head_end=(
                            node.nodelist[0].pos
                            if node.nodelist
                            else node.pos + node.len
                        ),
                        content=(
                            extract_text(node).strip()
                            if include_content
                            else None
                        ),
                    )

                    # Attach the environment to its parent.
                    stack[-1]["children"].append(env_node)

                    # Push the environment onto the stack.
                    stack.append(env_node)

                    # Recursively process the environment's contents.
                    visit(node.nodelist or [])

                    # Pop the environment after processing its contents.
                    stack.pop()

                # Step 9.4: Traverse groups without creating additional nodes.
                elif isinstance(node, LatexGroupNode):
                    visit(node.nodelist or [])

                # Step 9.5: Ignore literal text nodes in the tree structure.
                elif isinstance(node, LatexCharsNode):
                    continue

                # Step 9.6: Handle other nodes that contain nested nodes.
                elif hasattr(node, "nodelist"):
                    visit(node.nodelist or [])

        # Step 10: Start traversing the parsed LaTeX document.
        visit(nodes)

        # Sections never closed by a later section end at the document
        # body's end. Trim trailing whitespace so every section span ends on
        # its last real character.
        def finalize_spans(n):
            if n["type"] == "section":
                end = n["end"] if n["end"] is not None else body_end
                n["end"] = max(
                    n["head_end"],
                    n["start"] + len(source[n["start"]:end].rstrip()),
                )
            for child in n["children"]:
                finalize_spans(child)

        finalize_spans(root)
        root["end"] = len(source[:body_end].rstrip())  # document-level append position

        # Step 11: Return the result in the requested format.
        if return_type == "nested":
            return root

        if return_type == "tree":

            # Convert the hierarchy to a readable, indented tree string.
            return self._tree_to_string(root).rstrip()

        # Convert the hierarchy to a flat dictionary keyed by node IDs.
        return self._tree_to_dict(root)

    @staticmethod
    def find_node(tree, path):
        """
        Args:
            tree: Nested tree from build_cascade_structure("nested").
            path: List of node titles, e.g. ["[section, Analysis]", "proof"].
        Returns:
            The node dict at that path (first match per level), or None.
        """
        def norm(text):
            return " ".join(text.split()).casefold()

        current = tree
        for title in path:
            current = next(
                (
                    child for child in current["children"]
                    if norm(child["title"]) == norm(title)
                ),
                None,
            )

            if current is None:
                return None

        return current

    def append_text_after(self, tree, path, text):
        """
        Append text to a node identified by its hierarchical path.

        Args:
            tree: Nested tree dictionary.
            path: List of node titles representing the path.
            text: Text to append after the target node's content.

        Returns:
            True if the target node is found; otherwise False.
        """
        # Start from the root.
        current = tree

        # Find each node along the specified path.
        for title in path:
            current = next(
                (
                    child for child in current.get("children", [])
                    if child["title"] == title
                ),
                None,
            )

            # Stop if a path component is not found.
            if current is None:
                return False

        # Append text to the target node's content.
        current["content"] = (
            current.get("content", "").rstrip() + "\n" + text
        ).strip()

        return True
    
    def replace_text_inside(self, tree, path, text):
        """
        Replace the content of a leaf node identified by its hierarchical path.

        Args:
            tree: Nested tree dictionary.
            path: List of node titles representing the hierarchy.
            text: Replacement text.

        Returns:
            True if replacement succeeds; otherwise False.
        """
        # Start from the root.
        current = tree

        # Find the target node using the hierarchical path.
        for title in path:
            current = next(
                (
                    child for child in current.get("children", [])
                    if child["title"] == title
                ),
                None,
            )

            # Return False if the path cannot be resolved.
            if current is None:
                return False

        # Replace content only if the target is a leaf node.
        if current.get("children"):
            raise ValueError("Target node is not a leaf node.")

        # Replace the leaf node's content.
        current["content"] = text

        return True
    
    
    @staticmethod
    def _tree_to_dict(root: dict) -> dict:
        """
        Flatten a nested tree into a dictionary keyed by node ID.

        Each node retains its children's IDs instead of nested objects.
        """
        result = {}

        def walk(node: dict, parent_id: Optional[str] = None):
            item = {
                key: value
                for key, value in node.items()
                if key != "children"
            }

            item["parent_id"] = parent_id
            item["children"] = [
                child["id"] for child in node["children"]
            ]

            result[node["id"]] = item

            for child in node["children"]:
                walk(child, node["id"])

        walk(root)
        return result