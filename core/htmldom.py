"""Dependency-free tolerant HTML tree parser/serialiser.

Used instead of lxml/BeautifulSoup because the project must run on a bare
Python installation.  It intentionally implements only what the splitter
needs: parse, walk, extract text, split body children at major headings and
re-serialise well-formed XHTML fragments.
"""

from __future__ import annotations

from html import escape as _html_escape
from html.parser import HTMLParser
from typing import Dict, Iterable, Iterator, List, Optional

VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
MAJOR_HEADING_TAGS = {"h1", "h2"}
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SKIP_TEXT_TAGS = {"head", "title", "script", "style", "nav"}
BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "body", "br", "dd", "div", "dl", "dt", "figcaption",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main",
    "nav", "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}
WRAPPER_TAGS = {"div", "section", "article", "main", "header", "footer", "aside", "blockquote"}
RAW_TEXT_TAGS = {"script", "style"}


class Node:
    __slots__ = ("tag", "attrs", "children", "text", "parent")

    def __init__(self, tag: Optional[str] = None, attrs: Optional[Dict[str, str]] = None,
                 text: str = "", parent: Optional["Node"] = None):
        self.tag = tag            # None for text nodes
        self.attrs: Dict[str, str] = attrs or {}
        self.children: List["Node"] = []
        self.text = text
        self.parent = parent

    # -- convenience ------------------------------------------------------- #
    @property
    def is_text(self) -> bool:
        return self.tag is None

    def attr(self, name: str, default: str = "") -> str:
        return self.attrs.get(name, default)

    def get(self, name: str, default: str = "") -> str:
        return self.attrs.get(name, default)

    def append(self, child: "Node") -> "Node":
        child.parent = self
        self.children.append(child)
        return child

    def remove(self, child: "Node") -> None:
        if child in self.children:
            self.children.remove(child)

    def clone_shallow(self) -> "Node":
        return Node(self.tag, dict(self.attrs), self.text)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack: List[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = (tag or "").lower()
        if not tag:
            return
        node = Node(tag, {k.lower(): (v if v is not None else "") for k, v in attrs})
        self.stack[-1].append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs) -> None:
        tag = (tag or "").lower()
        if not tag:
            return
        node = Node(tag, {k.lower(): (v if v is not None else "") for k, v in attrs})
        self.stack[-1].append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = (tag or "").lower()
        if not tag:
            return
        # pop up to the matching open element; unmatched close tags are ignored
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].append(Node(None, text=data))

    def handle_comment(self, data: str) -> None:
        return  # comments are intentionally dropped


def parse_html(html: str) -> Node:
    builder = _TreeBuilder()
    try:
        builder.feed(html or "")
        builder.close()
    except Exception:
        # HTMLParser is tolerant, but never let a malformed tail crash the run
        pass
    return builder.root


def find_first(node: Node, tags: Iterable[str]) -> Optional[Node]:
    wanted = set(tags)
    for el in iter_elements(node):
        if el.tag in wanted:
            return el
    return None


def iter_elements(node: Node, tags: Optional[set] = None) -> Iterator[Node]:
    """Yield descendant elements, optionally restricted to the given tag set."""
    for child in node.children:
        if child.tag is None:
            continue
        if tags is None or child.tag in tags:
            yield child
        yield from iter_elements(child, tags)


def text_content(node: Node, skip_tags: Optional[set] = None, join_blocks: bool = True) -> str:
    """Visible text with block boundaries turned into spaces."""
    skip = SKIP_TEXT_TAGS | set(skip_tags or set())
    parts: List[str] = []
    for child in node.children:
        if child.tag is None:
            parts.append(child.text)
        elif child.tag in skip:
            continue
        elif child.tag in RAW_TEXT_TAGS:
            continue
        else:
            inner = text_content(child, skip_tags=skip_tags, join_blocks=join_blocks)
            if join_blocks and child.tag in BLOCK_TAGS:
                parts.append(" " + inner + " ")
            else:
                parts.append(inner)
    return "".join(parts)


def normalized_text(node: Node, skip_tags: Optional[set] = None) -> str:
    import re

    return re.sub(r"\s+", " ", text_content(node, skip_tags=skip_tags)).strip()


def _esc_text(text: str) -> str:
    return _html_escape(text or "", quote=False)


def _esc_attr(value: str) -> str:
    return _html_escape(value or "", quote=True)


def serialize(node: Node) -> str:
    if node.tag is None:
        return _esc_text(node.text)
    if node.tag == "#document":
        return "".join(serialize(c) for c in node.children)
    tag = node.tag
    attrs = "".join(f' {k}="{_esc_attr(v)}"' for k, v in node.attrs.items())
    if tag in VOID_TAGS:
        return f"<{tag}{attrs}/>"
    inner = "".join(serialize(c) for c in node.children)
    if tag in RAW_TEXT_TAGS:
        return f"<{tag}{attrs}>{inner}</{tag}>"
    return f"<{tag}{attrs}>{inner}</{tag}>"


def serialize_children(nodes: Iterable[Node]) -> str:
    return "".join(serialize(n) for n in nodes)


# --------------------------------------------------------------------------- #
# Body splitting at major headings
# --------------------------------------------------------------------------- #
def _direct_major_count(node: Node) -> int:
    return sum(1 for c in node.children if c.tag in MAJOR_HEADING_TAGS)


def _has_substance(nodes: List[Node]) -> bool:
    """True if chunk has content other than whitespace and headings."""
    for n in nodes:
        if n.tag is None:
            if n.text.strip():
                return True
        elif n.tag in MAJOR_HEADING_TAGS:
            continue
        elif n.tag in {"img", "image", "svg", "table", "ul", "ol", "figure"}:
            return True
        else:
            # paragraph/div/etc with text or an image counts as substance
            if normalized_text(n) or list(iter_elements(n, {"img", "image", "svg"})):
                return True
    return False


def _has_leading_heading(node: Node) -> bool:
    """Wrapper atom with a direct or nested major heading counts as a chunk starter."""
    return node.tag in WRAPPER_TAGS and _count_chunk_starters(node.children) >= 1


def _wrap_like(original: Node, children: List[Node]) -> Node:
    clone = Node(original.tag, dict(original.attrs))
    for c in children:
        clone.append(c)
    return clone


def _is_cover_only(nodes: List[Node]) -> bool:
    """A leading chunk consisting solely of image(s) and no visible text."""
    has_image = False
    for n in nodes:
        if n.tag is None:
            if n.text.strip():
                return False
            continue
        if normalized_text(n):
            return False
        if n.tag in {"img", "image", "svg"} or list(iter_elements(n, {"img", "image", "svg"})):
            has_image = True
    return has_image


def _count_chunk_starters(children: List[Node]) -> int:
    n = 0
    for c in children:
        if c.tag in MAJOR_HEADING_TAGS:
            n += 1
        elif c.tag in WRAPPER_TAGS and _direct_major_count(c) >= 1:
            n += 1
    return n


def _split_container(children: List[Node]) -> List[List[Node]]:
    atoms: List[Node] = []
    for child in children:
        if child.tag in WRAPPER_TAGS and _count_chunk_starters(child.children) > 1:
            sub = _split_container(child.children)
            if len(sub) > 1:
                for chunk in sub:
                    if chunk:
                        atoms.append(_wrap_like(child, chunk))
                continue
        atoms.append(child)

    chunks: List[List[Node]] = []
    current: List[Node] = []
    for atom in atoms:
        is_bare_heading = atom.tag in MAJOR_HEADING_TAGS
        is_wrapper_heading = _has_leading_heading(atom)
        starts = False
        if is_wrapper_heading or is_bare_heading:
            starts = True
            if current and _is_cover_only(current):
                # A cover image immediately followed by the title/chapter is one unit.
                starts = False
            elif is_bare_heading and current and not _has_substance(current):
                # consecutive bare headings (title + subtitle) stay together
                starts = False
        if starts and current:
            if any((c.tag is not None or c.text.strip()) for c in current):
                chunks.append(current)
            current = []
        current.append(atom)
    if current and any((c.tag is not None or c.text.strip()) for c in current):
        chunks.append(current)
    return chunks


def split_body_into_chunks(document: Node) -> List[List[Node]]:
    """Split a full HTML document's body into heading-delimited chunks.

    Returns a list of sibling-node chunks.  Each chunk can be re-wrapped in the
    original <head> to form a complete, well-formed XHTML document.
    """
    html = find_first(document, ["html"])
    scope = html or document
    body = find_first(scope, ["body"])
    target = body or scope
    return _split_container(target.children)


def document_language(document: Node) -> str:
    html = find_first(document, ["html"])
    if html:
        return html.attr("lang") or html.attr("xml:lang") or ""
    return ""


def document_title(document: Node) -> str:
    t = find_first(document, ["title"])
    return normalized_text(t) if t else ""
