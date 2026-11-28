"""Text KeyValues codec for Steam's config.vdf.

Keys keep their spelling and order, and strings keep their escape sequences
verbatim, so everything this tool does not touch is written back unchanged.
"""

import re
from typing import TypeAlias, Union

Node: TypeAlias = list[tuple[str, Union[str, "Node"]]]

TOKENS = re.compile(r'\s+|//[^\n]*|"((?:\\.|[^"\\])*)"|([{}])|([^\s{}"]+)')


def loads(text: str) -> Node:
    root: Node = []
    stack = [root]
    key: str | None = None
    position = 0
    for match in TOKENS.finditer(text):
        if match.start() != position:
            raise ValueError("Invalid token in config.vdf")
        position = match.end()
        quoted, brace, bare = match.groups()
        if brace == "{":
            if key is None or len(stack) >= 64:
                raise ValueError("Invalid config.vdf structure")
            child: Node = []
            stack[-1].append((key, child))
            stack.append(child)
            key = None
        elif brace == "}":
            if key is not None or len(stack) == 1:
                raise ValueError("Invalid config.vdf structure")
            stack.pop()
        elif quoted is not None or bare is not None:
            token = quoted if quoted is not None else bare
            assert token is not None
            if bare is not None and bare.startswith("["):
                raise ValueError("Conditional config.vdf entries are not supported")
            if key is None:
                key = token
            else:
                stack[-1].append((key, token))
                key = None
    if position != len(text) or len(stack) != 1 or key is not None:
        raise ValueError("Incomplete config.vdf")
    return root


def dumps(node: Node) -> str:
    lines: list[str] = []

    def write(items: Node, depth: int) -> None:
        indent = "\t" * depth
        for key, value in items:
            if isinstance(value, list):
                lines.extend((f'{indent}"{key}"', f"{indent}{{"))
                write(value, depth + 1)
                lines.append(f"{indent}}}")
            else:
                lines.append(f'{indent}"{key}"\t\t"{value}"')

    write(node, 0)
    return "\n".join(lines) + "\n"


def child(node: Node, key: str) -> Node | None:
    """First object named key, compared case-insensitively like Steam does."""
    for name, value in node:
        if name.casefold() == key.casefold() and isinstance(value, list):
            return value
    return None


def path(node: Node, *keys: str) -> Node | None:
    current: Node | None = node
    for key in keys:
        current = child(current, key) if current is not None else None
    return current
