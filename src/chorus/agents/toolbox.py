"""The shared toolbox: tools the agents write for themselves, one registry per chat.

A chat starts with an empty toolbox. `create_tool` validates a tool and stores it here; every
agent and sub-agent of the chat is then offered it as a real tool on its next model call. The
registry lives on the ChatRuntime, so deleting the chat drops it, and it can be rebuilt from
the event log alone (`Toolbox.rebuild`): fold the `create_tool` tool_started events whose
tool_finished says ok.

Validation here is the first of three layers (docs/notes/NOTES-massive.md): a restricted AST,
restricted builtins inside the child, and the OS sandbox around the child (agents/sandbox.py).
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from typing import Any

BUILTIN_TOOL_NAMES: tuple[str, ...] = (
    "submit_answer", "board_search", "board_get", "delegate", "create_tool", "list_tools",
)
RESERVED_NAMES = frozenset(BUILTIN_TOOL_NAMES) | {"noop", "run", "market", "today", "days_ago", "ticker"}
ALLOWED_IMPORTS: tuple[str, ...] = (
    "math", "statistics", "datetime", "json", "re", "itertools", "collections", "functools", "decimal", "random", "time",
)
MAX_CODE_BYTES = 8192
MAX_DESCRIPTION_CHARS = 600
MAX_SCHEMA_BYTES = 4096
MAX_TOOLS = 24
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,47}$")

FORBIDDEN_NAMES = frozenset(
    {
        "eval", "exec", "open", "__import__", "globals", "locals", "compile", "input", "getattr", "setattr",
        "delattr", "vars", "dir", "breakpoint", "help", "memoryview", "type", "object", "super", "classmethod",
        "staticmethod", "property", "exit", "quit",
    }
)
# Attributes that lead from an allowed module back to the interpreter (statistics.sys, ...).
FORBIDDEN_ATTRS = frozenset(
    {
        "sys", "os", "modules", "builtins", "subprocess", "socket", "importlib", "environ", "system", "popen",
        "gi_frame", "f_globals", "f_builtins", "f_back", "tb_frame", "cr_frame", "func_globals", "mro",
    }
)
_FORBIDDEN_NODES: tuple[type, ...] = (
    ast.Global, ast.Nonlocal, ast.ClassDef, ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith,
    ast.Yield, ast.YieldFrom,
)
_SCHEMA_TYPES = ("string", "integer", "number", "boolean", "array", "object")
_SCHEMA_KEYS = ("description", "enum", "minimum", "maximum", "default")


class ToolRejected(ValueError):
    """Why a tool was not accepted, in words the model can act on."""


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    code: str
    author: str  # the request label it was written for, such as R2
    version: int = 1
    uses: int = 0

    def schema(self) -> dict[str, Any]:
        """As an entry of the Anthropic `tools` array."""
        return {"name": self.name, "description": self.description, "input_schema": self.parameters}

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name, "description": self.description, "parameters": self.parameters,
            "author": self.author, "version": self.version, "times_used": self.uses,
        }

    def signature(self) -> str:
        props = self.parameters.get("properties", {})
        required = set(self.parameters.get("required", []))
        parts = [f"{k}: {v.get('type', 'any')}" + ("" if k in required else "?") for k, v in props.items()]
        return f"{self.name}({', '.join(parts)})"


# ---- validation ----


def validate_name(name: object) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ToolRejected("name must be snake_case: a lower-case letter, then 2 to 47 letters, digits or '_'.")
    if name in RESERVED_NAMES:
        raise ToolRejected(f"{name!r} is a reserved name; choose another.")
    return name


def _clean_schema(node: object, where: str, depth: int = 0) -> dict[str, Any]:
    if not isinstance(node, dict):
        raise ToolRejected(f"parameters: {where} must be a JSON Schema object.")
    if depth > 4:
        raise ToolRejected("parameters: the schema is nested too deeply.")
    typ = node.get("type")
    if typ not in _SCHEMA_TYPES:
        raise ToolRejected(f"parameters: {where} needs \"type\", one of {', '.join(_SCHEMA_TYPES)}.")
    out: dict[str, Any] = {"type": typ}
    for key in _SCHEMA_KEYS:
        if key in node:
            out[key] = node[key]
    if "description" in out and not isinstance(out["description"], str):
        raise ToolRejected(f"parameters: {where}.description must be a string.")
    if "enum" in out and (not isinstance(out["enum"], list) or not out["enum"]):
        raise ToolRejected(f"parameters: {where}.enum must be a non-empty list.")
    if typ == "array":
        out["items"] = _clean_schema(node.get("items", {"type": "string"}), where + ".items", depth + 1)
    if typ == "object":
        props = node.get("properties", {})
        if not isinstance(props, dict):
            raise ToolRejected(f"parameters: {where}.properties must be an object.")
        clean: dict[str, Any] = {}
        for key, sub in props.items():
            if not isinstance(key, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,47}$", key):
                raise ToolRejected(f"parameters: {key!r} is not a valid parameter name.")
            clean[key] = _clean_schema(sub, f"{where}.{key}" if depth else key, depth + 1)
        required = node.get("required", [])
        if not isinstance(required, list) or any(r not in clean for r in required):
            raise ToolRejected(f"parameters: {where}.required must list names that are in properties.")
        out["properties"] = clean
        out["required"] = [str(r) for r in required]
    return out


def validate_parameters(parameters: object) -> dict[str, Any]:
    """A cleaned copy of the input schema: a plain object schema the API is certain to accept."""
    if isinstance(parameters, str):
        try:
            parameters = json.loads(parameters)
        except ValueError:
            raise ToolRejected("parameters must be a JSON Schema object, not a string.") from None
    if not isinstance(parameters, dict):
        raise ToolRejected("parameters must be a JSON Schema object with type \"object\".")
    if parameters.get("type", "object") != "object":
        raise ToolRejected("parameters: the top level must have type \"object\".")
    schema = _clean_schema({**parameters, "type": "object"}, "parameters")
    if len(json.dumps(schema)) > MAX_SCHEMA_BYTES:
        raise ToolRejected(f"parameters: the schema is larger than {MAX_SCHEMA_BYTES} bytes.")
    return schema


def validate_code(code: object) -> str:
    """Static checks on the source. Raises ToolRejected naming the line to fix."""
    if not isinstance(code, str) or not code.strip():
        raise ToolRejected("code must be Python source that defines run(args).")
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise ToolRejected(f"code is larger than {MAX_CODE_BYTES} bytes; make it smaller.")
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise ToolRejected(f"syntax error on line {e.lineno}: {e.msg}.") from None
    except (ValueError, RecursionError):
        raise ToolRejected("code could not be parsed.") from None

    def bad(node: ast.AST, what: str) -> ToolRejected:
        return ToolRejected(f"line {getattr(node, 'lineno', '?')}: {what}")

    for node in ast.walk(tree):
        if isinstance(node, _FORBIDDEN_NODES):
            raise bad(node, f"{type(node).__name__} is not allowed in a tool.")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in ALLOWED_IMPORTS:
                    raise bad(node, f"import of {alias.name!r} is not allowed. Allowed: {', '.join(ALLOWED_IMPORTS)}.")
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                raise bad(node, f"import from {node.module!r} is not allowed. Allowed: {', '.join(ALLOWED_IMPORTS)}.")
            if any(a.name == "*" or a.name.startswith("_") or a.name in FORBIDDEN_ATTRS for a in node.names):
                raise bad(node, "that name cannot be imported.")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in FORBIDDEN_ATTRS:
                raise bad(node, f"attribute {node.attr!r} is not allowed (no underscore or interpreter attributes).")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or "__" in node.id:
                raise bad(node, f"name {node.id!r} is not allowed.")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            raise bad(node, "string constants may not contain '__'.")
        elif isinstance(node, ast.arg) and "__" in node.arg:
            raise bad(node, f"argument name {node.arg!r} is not allowed.")
        elif isinstance(node, (ast.FunctionDef, ast.alias)) and "__" in (node.name or ""):
            raise bad(node, "names may not contain '__'.")
    runs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"]
    if len(runs) != 1:
        raise ToolRejected("code must define exactly one top-level function: def run(args): ...")
    a = runs[0].args
    if len(a.args) != 1 or a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs:
        raise ToolRejected("run must take exactly one argument: def run(args): ...")
    return code


def validate_tool(name: object, description: object, parameters: object, code: object) -> tuple[str, str, dict[str, Any], str]:
    clean_name = validate_name(name)
    if not isinstance(description, str) or not description.strip():
        raise ToolRejected("description must say what the tool does, for the other agents who will use it.")
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise ToolRejected(f"description is longer than {MAX_DESCRIPTION_CHARS} characters.")
    return clean_name, description.strip(), validate_parameters(parameters), validate_code(code)


# ---- the registry ----


class Toolbox:
    """One chat's tools, in creation order. Not shared between chats."""

    def __init__(self) -> None:
        self.tools: dict[str, ToolSpec] = {}

    def __len__(self) -> int:
        return len(self.tools)

    def __contains__(self, name: object) -> bool:
        return name in self.tools

    def get(self, name: str) -> ToolSpec | None:
        return self.tools.get(name)

    def create(self, name: object, description: object, parameters: object, code: object, author: str) -> ToolSpec:
        """Add a tool, or replace the one with this name (whoever wrote it) and bump its version.
        Raises ToolRejected."""
        n, d, p, c = validate_tool(name, description, parameters, code)
        old = self.tools.get(n)
        if old is None and len(self.tools) >= MAX_TOOLS:
            raise ToolRejected(f"the toolbox is full ({MAX_TOOLS} tools); improve an existing tool instead.")
        spec = ToolSpec(n, d, p, c, author, version=(old.version + 1) if old else 1, uses=old.uses if old else 0)
        self.tools[n] = spec  # a replaced tool keeps its place in the order
        return spec

    def used(self, name: str) -> None:
        spec = self.tools.get(name)
        if spec is not None:
            spec.uses += 1

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self.tools.values()]

    def listing(self) -> list[dict[str, Any]]:
        return [t.summary() for t in self.tools.values()]

    def clear(self) -> None:
        self.tools.clear()

    # ---- rebuilding from the log ----

    def rebuild(self, events: list[Any], labels: dict[str, str] | None = None) -> Toolbox:
        """Replace the contents by folding tool events (wire dicts or Event objects, one chat,
        in order). `labels` maps request_id to label for the author field."""
        self.clear()
        labels = labels or {}
        pending: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for e in events:
            typ, payload = _event_parts(e)
            if typ not in ("tool_started", "tool_finished"):
                continue
            tool = payload.get("tool")
            who = (str(payload.get("agent_id")), str(payload.get("request_id")))
            if typ == "tool_started":
                if tool == "create_tool":
                    pending.setdefault(who, []).append(dict(payload.get("args") or {}))
                continue
            if tool == "create_tool":
                queue = pending.get(who) or []
                args = queue.pop(0) if queue else None
                if args is not None and payload.get("ok"):
                    try:
                        self.create(
                            args.get("name"), args.get("description"), args.get("parameters"), args.get("code"),
                            labels.get(who[1], ""),
                        )
                    except ToolRejected:
                        pass
            elif isinstance(tool, str) and tool in self.tools:
                self.used(tool)
        return self


def _event_parts(e: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(e, dict):
        return str(e.get("type")), dict(e.get("payload") or {})
    payload = e.payload
    dump = getattr(payload, "model_dump", None)
    return str(e.type), dump() if callable(dump) else dict(payload)
