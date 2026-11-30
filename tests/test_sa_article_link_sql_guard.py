"""Closed, test-time SQL inventory; no application imports or SQL execution.

This is a structural tripwire, not runtime ownership enforcement. New unresolved
flows require review, not another file-wide exemption.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import product
import os
from pathlib import Path
import re
import shutil
import sqlite3
import string
import textwrap

import pytest


LINKS = "sa_pick_article_links"
PROVENANCE = "sa_article_link_provenance"
OWNER = "src.sa.article_relationship_owner"
OWNER_WRITERS = {
    OWNER + "._apply_review_unit",
    OWNER + "._apply_human",
    OWNER + "._apply_legacy",
    "src.sa.article_link_writer.insert_stock_link",
}


UNKNOWN = "\x00"
SINKS = {"execute", "executemany", "executescript", "exec_driver_sql"}


@dataclass
class _Scope:
    name: str
    path: str
    node: ast.AST
    parent: _Scope | None
    bindings: dict = field(default_factory=lambda: defaultdict(list))
    imports: dict = field(default_factory=dict)


class _Source:
    """Finite AST expressions and actual callers, deliberately not Python eval.

    All branch assignments are unioned. Cycles, arbitrary calls, comprehensions
    and excessive expansions stay UNKNOWN and must receive a reviewed disposition.
    """

    def __init__(self, root):
        self.scopes = {}
        self.context = {}
        self.parents = {}
        self.calls = []
        self.references = []
        self.errors = []
        self.functions = defaultdict(list)
        self.container_mutations = []
        self.steps = 0
        self.module_hashes = {}
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            if path.suffix in {".sql", ".js", ".ts", ".sh"}:
                self.errors.append(f"{relative}: unreviewed executable source language")
            if path.suffix != ".py":
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
            except (SyntaxError, UnicodeError) as exc:
                self.errors.append(f"{relative}: parse failure: {exc}")
                continue
            module = "src." + relative.removesuffix(".py").replace("/", ".")
            self._index(tree, _Scope(module, relative, tree, None))
            self.module_hashes[module] = sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest()
        for node in self.container_mutations:
            if isinstance(node, ast.Name):
                owner = self._lookup(node.id, self.context[id(node)])
                if owner:
                    name = node.id
                    if name in owner.imports:
                        module, _, name = owner.imports[name].rpartition(".")
                        owner = self.scopes.get(module)
                    if owner:
                        owner.bindings[name].append(None)
        self.callers = defaultdict(list)
        for call in self.calls:
            for name in sorted(self._call_names(call.func)):
                self.callers[name].append(call)

    def _bind(self, target, value, scope):
        if isinstance(target, ast.Name):
            scope.bindings[target.id].append(value)
        elif isinstance(target, ast.Subscript):
            self.container_mutations.append(target.value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            if isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts):
                for lhs, rhs in zip(target.elts, value.elts):
                    self._bind(lhs, rhs, scope)
            else:
                for index, lhs in enumerate(target.elts):
                    element = ast.Subscript(value=value, slice=ast.Constant(value=index))
                    ast.copy_location(element, target)
                    self.context[id(element)] = scope
                    self._bind(lhs, element, scope)

    def _index(self, node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = _Scope(scope.name + "." + node.name, scope.path, node, scope)
            if not isinstance(node, ast.ClassDef):
                self.functions[node.name].append(scope.name)
        self.scopes[scope.name] = scope
        self.context[id(node)] = scope
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            self.references.append(node)
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                self._bind(target, node.value, scope)
        elif isinstance(node, ast.AugAssign):
            value = ast.BinOp(left=ast.Name(id=node.target.id, ctx=ast.Load()),
                              op=node.op, right=node.value) if isinstance(node.target, ast.Name) else None
            if value:
                ast.copy_location(value, node)
                ast.copy_location(value.left, node)
                self.context[id(value)] = self.context[id(value.left)] = scope
            self._bind(node.target, value, scope)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            if isinstance(node.target, (ast.Tuple, ast.List)):
                for index, target in enumerate(node.target.elts):
                    value = ast.Subscript(value=node.iter, slice=ast.Constant(value=index))
                    value._loop_unpack = True
                    self.context[id(value)] = scope
                    self._bind(target, value, scope)
            else:
                self._bind(node.target, node.iter, scope)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                parts = scope.name.split(".")
                while scope.parent:
                    scope = scope.parent
                    parts = scope.name.split(".")
                module = ".".join(parts[:-node.level] + ([module] if module else []))
            for item in node.names:
                scope.imports[item.asname or item.name] = module + "." + item.name
        elif isinstance(node, ast.Import):
            for item in node.names:
                scope.imports[item.asname or item.name.split(".")[0]] = item.name
        if isinstance(node, ast.Call):
            self.calls.append(node)
            if (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                    and node.func.attr in {"append", "extend", "insert", "update", "setdefault"}):
                # The closed resolver does not model mutable containers.
                self.container_mutations.append(node.func.value)
        for child in ast.iter_child_nodes(node):
            self.parents[id(child)] = node
            self._index(child, scope)

    def _lookup(self, name, scope):
        while scope:
            if name in scope.bindings or name in scope.imports:
                return scope
            if isinstance(scope.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = scope.node.args
                if name in [a.arg for a in args.posonlyargs + args.args + args.kwonlyargs]:
                    return scope
            scope = scope.parent
        return None

    def _call_names(self, node, seen=frozenset()):
        if id(node) in seen:
            return set()
        seen = seen | {id(node)}
        scope = self.context.get(id(node))
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name):
                found = self._lookup(node.value.id, scope)
                if found and node.value.id in found.imports:
                    return {found.imports[node.value.id] + "." + node.attr}
                if node.value.id in {"self", "cls"}:
                    owner = scope
                    while owner and not isinstance(owner.node, ast.ClassDef):
                        owner = owner.parent
                    if owner and owner.name + "." + node.attr in self.scopes:
                        return {owner.name + "." + node.attr}
            # Include all matching methods for ambiguous receivers.
            return set(self.functions.get(node.attr, ())) | {node.attr}
        if isinstance(node, ast.Name):
            found = self._lookup(node.id, scope)
            if found and node.id in found.imports:
                return {found.imports[node.id]}
            if found and node.id in found.bindings:
                return set().union(*(self._call_names(v, seen) for v in found.bindings[node.id]))
            owner = scope
            while owner:
                if owner.name + "." + node.id in self.scopes:
                    return {owner.name + "." + node.id}
                owner = owner.parent
            return set(self.functions.get(node.id, ())) | {node.id}
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "getattr" and len(node.args) > 1
                and isinstance(node.args[1], ast.Constant)):
            return {node.args[1].value}
        return set()

    def _definitions(self, node, seen=frozenset()):
        """Only unwrap aliases/containers; keep actual expression ASTs for proof."""
        if node is None:
            return [None]
        if id(node) in seen:
            return []
        seen = seen | {id(node)}
        if isinstance(node, ast.Name):
            scope = self._lookup(node.id, self.context.get(id(node)))
            if scope:
                name = node.id
                if name in scope.imports:
                    imported = scope.imports[name]
                    if imported in self.scopes:
                        return [self.scopes[imported].node]
                    module, _, name = imported.rpartition(".")
                    scope = self.scopes.get(module)
                if scope:
                    return [leaf for value in scope.bindings.get(name, [])
                            for leaf in self._definitions(value, seen)]
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in {"values", "keys", "items"}:
                result = []
                for value in self._definitions(node.func.value, seen):
                    if value is None:
                        result.append(None)
                    if isinstance(value, ast.Dict):
                        if node.func.attr == "items":
                            for key, item in zip(value.keys, value.values):
                                pair = ast.Tuple(elts=[key, item], ctx=ast.Load())
                                self.context[id(pair)] = self.context[id(value)]
                                result.append(pair)
                        else:
                            result.extend(value.values if node.func.attr == "values" else value.keys)
                return result or [node]
            result = []
            for name in sorted(self._call_names(node.func)):
                function = self.scopes.get(name)
                if function and isinstance(function.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    result.extend(r.value for r in ast.walk(function.node) if isinstance(r, ast.Return)
                                  and self.context[id(r)] is function)
            return result or [node]
        return [node]

    def _parameter(self, scope, name, seen, proof):
        args = scope.node.args
        positional = args.posonlyargs + args.args
        method = bool(positional and positional[0].arg in {"self", "cls"})
        parameters = [a.arg for a in positional][int(method):]
        values = set()
        callers = self.callers.get(scope.name, [])
        proof.add(("callers", scope.name, tuple(sorted(
            (self.context[id(c)].name, ast.dump(c, include_attributes=False)) for c in callers))))
        for call in callers:
            argument = next((k.value for k in call.keywords if k.arg == name), None)
            if argument is None and name in parameters:
                index = parameters.index(name)
                if index < len(call.args):
                    argument = call.args[index]
            values |= self.resolve(argument, seen, proof)
        if not callers:
            return {UNKNOWN}
        return values or {UNKNOWN}

    def resolve(self, node, seen=frozenset(), proof=None):
        proof = proof if proof is not None else set()
        self.steps += 1
        if node is None or id(node) in seen or len(seen) > 30 or self.steps > 1500:
            return {UNKNOWN}
        seen = seen | {id(node)}
        scope = self.context.get(id(node))
        proof.add((scope.name if scope else "", ast.dump(node, include_attributes=False)))
        resolve = lambda value: self.resolve(value, seen, proof)
        combine = lambda a, b: {x + y for x, y in product(a, b)} if len(a) * len(b) <= 128 else {UNKNOWN}
        if isinstance(node, ast.Constant):
            return {str(node.value)} if isinstance(node.value, (str, int)) else {UNKNOWN}
        if isinstance(node, ast.Name):
            found = self._lookup(node.id, scope)
            if not found:
                return {UNKNOWN}
            if node.id in found.imports:
                symbol = found.imports[node.id]
                module, _, name = symbol.rpartition(".")
                imported = self.scopes.get(module)
                if imported:
                    return set().union(*(resolve(v) for v in imported.bindings.get(name, [None])))
                return {UNKNOWN}
            if node.id in found.bindings:
                values = [v for v in found.bindings[node.id]
                          if v is None or id(v) not in seen]
                if isinstance(found.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    values = [v for v in values if v is None or getattr(v, "lineno", 0) < node.lineno]
                return set().union(*(resolve(v) for v in values)) if values else {UNKNOWN}
            return self._parameter(found, node.id, seen, proof)
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return set().union(*(resolve(v) for v in node.elts)) if node.elts else {""}
        if isinstance(node, ast.Dict):
            return set().union(*(resolve(k) for k in node.keys)) if node.keys else {""}
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            leaves = []
            for value in self._definitions(node.value):
                if value is None:
                    leaves.append(None)
                    continue
                proof.add((scope.name, ast.dump(value, include_attributes=False)))
                if isinstance(value, ast.Dict):
                    leaves.extend(v for k, v in zip(value.keys, value.values)
                                  if isinstance(k, ast.Constant) and k.value == node.slice.value)
                elif isinstance(value, (ast.List, ast.Tuple)):
                    rows = value.elts if getattr(node, "_loop_unpack", False) else [value]
                    if (getattr(node, "_loop_unpack", False) and isinstance(node.value, ast.Call)
                            and isinstance(node.value.func, ast.Attribute) and node.value.func.attr == "items"):
                        rows = [value]
                    for row in rows:
                        if isinstance(row, (ast.List, ast.Tuple)) and isinstance(node.slice.value, int):
                            if 0 <= node.slice.value < len(row.elts):
                                leaves.append(row.elts[node.slice.value])
            return set().union(*(resolve(v) for v in leaves)) if leaves else {UNKNOWN}
        if isinstance(node, ast.IfExp):
            return resolve(node.body) | resolve(node.orelse)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return combine(resolve(node.left), resolve(node.right))
        if isinstance(node, ast.JoinedStr):
            result = {""}
            for value in node.values:
                result = combine(result, resolve(value.value if isinstance(value, ast.FormattedValue) else value))
            return result
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            # Placeholder counts cannot change a target or introduce another DML.
            left = resolve(node.left)
            if left <= {"?"}:
                return left
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            arguments = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
            result = set()
            options = [resolve(v) for v in arguments]
            combinations = 1
            for values in options:
                combinations *= len(values)
            if combinations > 128:
                return {UNKNOWN}
            for template in sorted(resolve(node.left)):
                for values in product(*(sorted(values) for values in options)):
                    try:
                        result.add(template % tuple(values))
                    except (ValueError, TypeError):
                        result.add(UNKNOWN)
                    if len(result) > 128:
                        return {UNKNOWN}
            return result
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            result = set()
            for template in resolve(node.func.value):
                current = {""}
                auto = 0
                try:
                    fields = list(string.Formatter().parse(template))
                except ValueError:
                    return {UNKNOWN}
                for literal, name, spec, conversion in fields:
                    current = combine(current, {literal})
                    if name is None:
                        continue
                    if name == "":
                        name, auto = str(auto), auto + 1
                    argument = (node.args[int(name)] if name.isdigit() and int(name) < len(node.args)
                                else next((k.value for k in node.keywords if k.arg == name), None))
                    current = combine(current, resolve(argument) if not spec and not conversion else {UNKNOWN})
                result |= current
            return result
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"keys", "values", "items"} and not node.args:
                result = set()
                for value in self._definitions(node.func.value):
                    if value is None:
                        result.add(UNKNOWN)
                        continue
                    proof.add((scope.name, ast.dump(value, include_attributes=False)))
                    if not isinstance(value, ast.Dict):
                        if isinstance(value, ast.DictComp) and node.func.attr == "values":
                            result |= resolve(value.value)
                        else:
                            result.add(UNKNOWN)
                    else:
                        elements = value.keys if node.func.attr == "keys" else value.values
                        result |= set().union(*(resolve(v) for v in elements if v is not None))
                return result or {UNKNOWN}
            if node.func.attr == "join" and len(node.args) == 1:
                # Only literal sequences or repeated bind markers. Arbitrary
                # mutable lists remain opaque rather than losing appended SQL.
                value = node.args[0]
                if isinstance(value, (ast.List, ast.Tuple)):
                    result = {""}
                    for index, item in enumerate(value.elts):
                        if index:
                            result = combine(result, resolve(node.func.value))
                        result = combine(result, resolve(item))
                    return result
                marker = value.elt if isinstance(value, ast.GeneratorExp) else value
                if resolve(marker) <= {"?"}:
                    return {"?"}
            if node.func.attr in {"lower", "upper", "strip", "replace"}:
                values = resolve(node.func.value)
                args = [resolve(v) for v in node.args]
                if (UNKNOWN not in values and all(UNKNOWN not in v and len(v) == 1 for v in args)
                        and not node.keywords):
                    try:
                        return {getattr(v, node.func.attr)(*(next(iter(a)) for a in args)) for v in values}
                    except (TypeError, ValueError):
                        pass
        if isinstance(node, ast.Call):
            result = set()
            for name in sorted(self._call_names(node.func)):
                function = self.scopes.get(name)
                if function:
                    proof.add((name, ast.dump(function.node, include_attributes=False)))
                if function and isinstance(function.node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    returns = [v for v in ast.walk(function.node) if isinstance(v, ast.Return)
                               and self.context[id(v)] is function]
                    result |= set().union(*(resolve(v.value) for v in returns)) if returns else {UNKNOWN}
            return result or {UNKNOWN}
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            resolve(node.value)
        return {UNKNOWN}


# The lexer preserves literal values as single tokens and discards comments.
# It does not interpret data that happens to contain SQL keywords as executable.
_LEX = re.compile(
    r"\s+|--[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|"
    r'"(?:""|[^"])*"|`(?:``|[^`])*`|\[[^\]]*\]|'
    r"[:@$][A-Za-z_]\w*|\?\d*|[A-Za-z_]\w*|\d+|<>|!=|<=|>=|==|[^\s]"
)


def _tokens(sql):
    tokens = []
    for match in _LEX.finditer(sql):
        value = match.group()
        if value.isspace() or value.startswith(("--", "/*")):
            continue
        if value[0] in '"`[':
            value = value[1:-1]
        tokens.append(value if value.startswith("'") else value.lower())
    return tokens


def _split(tokens, delimiter):
    result, start, depth = [], 0, 0
    for index, token in enumerate(tokens):
        depth += (token == "(") - (token == ")")
        if token == delimiter and depth == 0:
            result.append(tokens[start:index])
            start = index + 1
    return result + [tokens[start:]]


def _peel(tokens):
    while tokens[:1] == ["("] and tokens[-1:] == [")"]:
        depth = 0
        for index, token in enumerate(tokens):
            depth += (token == "(") - (token == ")")
            if depth == 0:
                break
        if index != len(tokens) - 1:
            break
        tokens = tokens[1:-1]
    return tokens


def _conjuncts(tokens):
    tokens = _peel(tokens)
    if len(_split(tokens, "or")) != 1:
        return []
    return [_peel(t) for t in _split(tokens, "and")]


def _identifier(token):
    # SQLite accepts single quotes in identifier positions, including trigger
    # DML targets. Do not unquote string values elsewhere in the SQL lexer.
    return token[1:-1].replace("''", "'").lower() if token.startswith("'") else token


def _relation(tokens):
    """Keep schema identity: unqualified reads can be shadowed by TEMP/CTEs."""
    if not tokens:
        return "", UNKNOWN, UNKNOWN, []
    schema, table, rest = "", _identifier(tokens[0]), tokens[1:]
    if rest[:1] == ["."] and len(rest) > 1:
        schema, table, rest = table, _identifier(rest[1]), rest[2:]
    alias = table
    if rest[:1] == ["as"] and len(rest) > 1:
        alias, rest = _identifier(rest[1]), rest[2:]
    elif rest and rest[0] not in {"set", "where", "join", "on", "(", "values", "select"}:
        alias, rest = _identifier(rest[0]), rest[1:]
    return schema, table, alias, rest


def _row_guard(predicate, outer):
    p = _peel(predicate)
    if p[:3] != ["not", "exists", "("] or p[-1:] != [")"]:
        return False
    inner = p[3:-1]
    if inner[:3] != ["select", "1", "from"]:
        return False
    schema, table, alias, rest = _relation(inner[3:])
    if (schema, table) != ("main", PROVENANCE) or alias == outer or rest[:1] != ["where"]:
        return False
    equality = [alias, ".", "link_id", "=", outer, ".", "link_id"]
    return rest[1:] in (equality, equality[4:] + ["="] + equality[:3])


def _insert_guard(tokens, rest):
    # Closed INSERT ... SELECT bind expressions WHERE NOT EXISTS occupied-scope.
    if rest[:1] != ["("]:
        return False
    try:
        close = rest.index(")")
        columns = [v[0] for v in _split(rest[1:close], ",") if len(v) == 1]
        select = rest[close + 1:]
        if select[:1] != ["select"]:
            return False
        head, where = _split(select[1:], "where")
        sources = _split(head, "from")
        values = _split(sources[0], ",")
        fields = dict(zip(columns, values, strict=True))
        lineage, article, role, anchor = (fields[k] for k in
                                         ("lineage_id", "article_id", "role", "event_anchor_date"))
    except (ValueError, KeyError):
        return False
    candidate = None
    if len(sources) == 2:
        schema, table, candidate, remainder = _relation(sources[1])
        if schema or remainder or table != "candidate" or candidate in {LINKS, PROVENANCE}:
            return False
        keys = ["lineage_id", "article_id", "role", "event_anchor_date",
                "evidence_codes", "supersedes_link_id", "linked_at"]
        prefix = _tokens("WITH candidate(" + ",".join(keys) + ") AS (VALUES (?,?,?,?,?,?,?))")
        if tokens[:len(prefix)] != prefix or tokens[len(prefix):len(prefix) + 1] != ["insert"]:
            return False
        if any(fields[k] != [candidate, ".", k] for k in keys):
            return False
    elif len(sources) != 1 or any(
            len(value) != 1 or not (value[0].startswith((":", "@", "$", "'")) or value[0].isdigit())
            for value in (lineage, article, role, anchor)):
        return False
    for predicate in _conjuncts(where):
        if predicate[:3] != ["not", "exists", "("] or predicate[-1:] != [")"]:
            continue
        inner = predicate[3:-1]
        if inner[:3] != ["select", "1", "from"]:
            continue
        schema, table, occupied, after = _relation(inner[3:])
        if (schema, table) != ("main", LINKS) or after[:1] != ["join"]:
            continue
        schema, sidecar, provenance, after = _relation(after[1:])
        if ((schema, sidecar) != ("main", PROVENANCE)
                or provenance == occupied or candidate in {occupied, provenance}
                or after[:1] != ["on"]):
            continue
        pieces = _split(after[1:], "where")
        if len(pieces) != 2:
            continue
        join, condition = pieces
        if join != [provenance, ".", "link_id", "=", occupied, ".", "link_id"]:
            continue
        l, a, r, e = ("".join(v) for v in (lineage, article, role, anchor))
        # Match boolean structure, including the exact three role/anchor arms.
        expected = _tokens(
            f"{occupied}.revoked_at IS NULL AND {occupied}.lineage_id={l} AND {occupied}.role={r} AND "
            f"({r}='entry' OR ({r}='exit' AND {occupied}.event_anchor_date IS {e}) OR "
            f"({r}='update' AND {occupied}.article_id={a} AND "
            f"COALESCE({occupied}.event_anchor_date,'')=COALESCE({e},'')))")
        if candidate:
            expected = _tokens(
                f"{occupied}.revoked_at IS NULL AND {occupied}.lineage_id={l} AND ("
                f"({occupied}.role='entry' AND {r}='entry') OR "
                f"({occupied}.role='exit' AND {r}='exit' AND {occupied}.event_anchor_date IS {e}) OR "
                f"({occupied}.role='update' AND {r}='update' AND {occupied}.article_id={a} AND "
                f"COALESCE({occupied}.event_anchor_date,'')=COALESCE({e},'')))")
        if {tuple(v) for v in _conjuncts(condition)} == {tuple(v) for v in _conjuncts(expected)}:
            return True
    return False


def _sql_issues(sql, owned):
    tokens = _tokens(sql)
    issues = []
    # Trigger headers are DDL; body statements still receive the same DML check.
    trigger = tokens[:2] in (["create", "trigger"], ["create", "temp"])
    if trigger and "begin" in tokens:
        tokens = tokens[tokens.index("begin") + 1:]
    for statement in _split(tokens, ";"):
        if not statement or statement[0] == "explain":
            continue
        if statement[0] not in {
            "select", "with", "insert", "update", "delete", "replace", "create",
            "alter", "drop", "pragma", "begin", "commit", "rollback", "savepoint",
            "release", "end", "vacuum", "reindex", "analyze",
        } and UNKNOWN not in statement[0]:
            issues.append("unrecognized executable SQL statement")
        for index, verb in enumerate(statement):
            if verb not in {"insert", "update", "delete", "replace"}:
                continue
            tail = statement[index + 1:]
            conflict = tail[:1] == ["or"]
            if conflict:
                tail = tail[2:]
            if verb in {"insert", "replace", "delete"}:
                if tail[:1] not in (["into"], ["from"]):
                    continue
                tail = tail[1:]
            schema, table, alias, rest = _relation(tail)
            if table != LINKS:
                continue
            if owned:
                continue
            guarded = False
            unsafe_branch = (conflict or verb == "replace" or "conflict" in statement
                             or schema not in {"", "main"})
            if not unsafe_branch and verb in {"update", "delete"}:
                pieces = _split(rest, "where")
                if len(pieces) == 2:
                    guarded = any(_row_guard(p, alias) for p in _conjuncts(pieces[1]))
            elif not unsafe_branch and verb == "insert":
                guarded = _insert_guard(statement, rest)
            if not guarded:
                issues.append(f"unguarded {verb.upper()} {LINKS}")
    return issues


def _closed_single_statement(sql):
    """SQLite execute rejects stacked statements, unlike executescript.

    A fixed read root cannot become DML through a later expression. For DML on
    other tables, require the complete target AND the following grammar token;
    "UPDATE main " alone could still acquire ".sa_pick_article_links".
    WITH is safe only when its actual root verb precedes every unknown fragment.
    """
    prefix = sql.partition(UNKNOWN)[0]
    tokens = _tokens(prefix)
    if not tokens:
        return False
    if tokens[0] == "with":
        depth = 0
        root = None
        for index, token in enumerate(tokens[1:], 1):
            depth += (token == "(") - (token == ")")
            if depth == 0 and token in {"select", "insert", "update", "delete", "replace"}:
                root = index
                break
        if root is None:
            return False
        tokens = tokens[root:]
    if tokens[0] in {"select", "pragma", "explain"}:
        return True
    verb, tail = tokens[0], tokens[1:]
    if verb not in {"insert", "update", "delete", "replace"}:
        return False
    if tail[:1] == ["or"]:
        tail = tail[2:]
    if verb in {"insert", "replace", "delete"}:
        if tail[:1] not in (["into"], ["from"]):
            return False
        tail = tail[1:]
    _, table, _, rest = _relation(tail)
    if table in {LINKS, UNKNOWN, ""}:
        return False
    following = {"update": {"set"}, "delete": {"where", "returning", "limit"},
                 "insert": {"(", "values", "select", "default"},
                 "replace": {"(", "values", "select", "default"}}
    return bool(rest and rest[0] in following[verb])


# Exact dependency fingerprints for reviewed opaque, non-link flows go here.
# These are NOT module exemptions: resolved link SQL is always checked first,
# and an edited builder or new helper caller changes the fingerprint.
_REVIEWED = {
    # Tuple-returning _fresh_statements/_v1_migration_statements: calibration
    # CREATE/ALTER and fixed calibration-table INSERT/UPDATE only.
    # Rechecked after lifespan gained SA composition; calibration SQL and its
    # call are unchanged, but the caller and enclosing module are proof inputs.
    "src.investor_profile_calibration_schema.migrate_calibration_schema": {
        "2a0f541e4e8a333cb5a8480c1b4216a4afcf5abfc1cdf780c7c3238aa81a2a9a",
    },
    # Revalidated closure/delete ordering over PROFILE_TABLE_SQL minus two
    # exclusions. _DISPOSAL_PROOF pins the actual domain and validation path.
    "src.lifecycle_investigation.disposal.apply_disposal_stage": {
        "40ac3a76fb2c849bfe7e0e2123f7657b439cf021593847816ca758dedc98b6b9",
    },
    # Finite TABLES/INDEXES/TRIGGERS; trigger bodies only SELECT RAISE.
    "src.lifecycle_investigation.schema._install_on_connection": {
        "daa1a2b496f0d4d2fe2dc3e8d7da332c6a33472ea1a9a1b76a860c5f8c14a47e",
    },
    # Three local list_* callers build SELECTs. Exact callers and their
    # modules are inputs; an additional SQL caller is not accepted.
    "src.macro_calendar.local_store.MacroCalendarLocalStore._list_query": {
        "70f357b6c0ac40f5b9cf7d4268fe61d896075d507f5c74c5314ef7e571feb699",
    },
    # _DDL is tables/indexes plus generated SELECT RAISE triggers, not DML.
    # Output envelopes only: the shared model-record capacity, no link DML.
    "src.sa.article_review_schema.install_review_schema": {
        "4629488caf1e3b44a32a11b5aac76a78bd7888a8cd1f717a894b478395904c52",
    },
    # Explicit v14 migration: finite DDL and exact-column copy, with transaction,
    # source fingerprint, FK and integrity validation. No supplied SQL fragments.
    # Rechecked with the v14 execution-state installer; it has resolved fixed DDL.
    "src.sa.article_link_schema.install_link_schema": {
        "6cc4a223deb1e394dd1bfc3ace0b1456bb03daf43b21765f88e0a1d53c5e9aec",
        "9c15bb76341b0e0fb37686cac173baeacc5e8b74b56326b8565674ab33f693b4",
    },
    # Offline exact-v13 DDL check, two fixed review tables, exact rowid/JSON
    # copy and FK recheck. No relationship table or caller-supplied SQL.
    "src.sa.article_review_payload_migration.upgrade_payload_capacity": {
        "96da9f169f502079d82fd657971ba402c4fab75114912849c777ea911389f4cb",
        "42f8dd7c2f9ec60b7844a88079a748f1d267de08f0a53cbef7fa131f6d6894f1",
        "1fce3d1d8222f00c67b07498ae0f0b9e7554aac8de2fd085a6292e643ab64c81",
    },
    # _SCHEMA + V3 identity triggers + V4 company statements. Script contains
    # news FTS trigger DML, but no article-link DML; changes invalidate review.
    "src.sa_capture_store._ensure_schema_through_v10": {
        "5a049f539362026ddcdfbf3c244b201f2be178e3967413b4273556eba01fd4e5",
    },
    # Genuine-empty, writer-locked install of the same _SCHEMA. complete_statement
    # splitting preserves trigger bodies; no new link DML or runtime SQL input.
    "src.sa_capture_store._initialize_empty_store": {
        "29c5dd12c798afc54c8099c0c3252808e0ea9cc0b3236bb431db2fd991ccf90d",
    },
    # Every appended probe has EXPLAIN, including the dynamic UPDATE probe.
    "src.sec_research.maintenance._dependencies": {
        "ba1fe66142934536a883e41dd74c25771d5365b4ab0864019aafebc15caa45e4",
    },
    # Recreates schema._DDL["sec_research_objects_no_delete"][2]: RAISE
    # trigger only. Its separately imported schema is an explicit input.
    "src.sec_research.maintenance._delete_registered": {
        "045d09c49ab9f3340cce459460a9d8835b84a442d8b5512d6c1b56068435d720",
    },
    # _DDL finite table/index map and generated RAISE triggers.
    "src.sec_research.schema.install": {
        "54425a28c92591a60b9eb50dc82ae30b7c814663a6c36887b97428764d6b010c",
    },
    # Fixed DROP INDEX/TABLE/TRIGGER roots; not INSERT/UPDATE/DELETE/REPLACE.
    "src.sec_research.schema_admin._drop_owned": {
        "39f9f97d22d7909e25e0f7a10cf364a6a8755f5f2339f41a05206c3da368f148",
    },
    # Installs the same imported, finite SEC _DDL map as schema.install.
    "src.sec_research.schema_admin.apply_schema_reset": {
        "a4793e900adf6c627bdbcd07de7dff424ae22e0fa823e88f672e1f6a75a0e6a7",
    },
    # Five callers: market, profile and V1/V2/V3 profile schema maps.
    # All are local CREATE maps; PROFILE_TRIGGER_SQL only SELECT RAISE.
    "src.security_lifecycle_schema._execute_schema": {
        "31e2bebf24fdeb61a527df1fb6f4436faaee4fe72019fd19a0487eb0623720ab",
        "95f5251a5666852040c7b670a1abf2b81bf36dc90b437e83d7485eea4551a926",
        "a38a8b3edf0178ab1c33dcd0ce3a7058c248bbab04947df9dc4c672ef251dbd0",
    },
    # SQLite metadata replay: anchored CREATE TABLE job_runs rewrite, then
    # only sqlite_master type=index/trigger entries. CREATE does not execute
    # trigger bodies; source-defined trigger bodies remain inventoried.
    "src.service.job_runs_store._upgrade_deferred_status": {
        "6a1dff2e4c07e010c533d32ecc313b668999f9d06807e3985a72f99b1febbf5d",
        "ff91032943c54cd1c0845acdef5a96c988dd13a7eecd33f0ad9ab71ce01982eb",
    },
    # Literal _SQLITE_SCHEMA.split(";"): CREATE TABLE/INDEX job_runs only.
    "src.service.job_runs_store.JobRunsLocalStore._ensure_schema": {
        "9782d5f84e73c8ff7bbe403d63b287cecf9224663daf7ba7abf9432691aad568",
    },
    # V1 and current identity maps are local CREATE TABLE/INDEX definitions.
    # ticker_identity_links is a different table, never the SA link target.
    "src.ticker_identity_schema.create_ticker_identity_schema": {
        "fa14eab6effe2a11458d3290a71ef4a3859c59379f5d97e97a59b0c997f4ce2a",
        "b6a18d66c50826709ff62662f489cbb66664be6f098fc3ab1c3afa8be92ce69a",
    },
    "src.ticker_identity_schema.create_v1_ticker_identity_schema": {
        "21e5a731ccd0a93237806e4aea495983e876ab7757e925ab387f5a9168f9b1d0",
        "1fd6ab86a876d2be5ce25dc7f14f00ee43377fb7d8d56b23e47a0612a5d3eca0",
    },
    # Fixed SELECT root; finite product overflow loses its prefix, not the
    # reviewed source proof. Filters remain bound, joins/order are fixed choices.
    # Rechecked after unrelated article planning changes in the caller module.
    "src.tools.backends.sqlite_backend.SqliteBackend.query_news_feed": {
        "22b1b98d8a9b8ba216243e202a1ecfafbd3212b6f3488561898971701a5494b5",
    },
    # No src callers at the frozen baseline. Empty caller set is pinned;
    # any new caller (including unknown SQL) invalidates this disposition.
    "src.tools.sa_digest_tools._fetch_dicts_local": {
        "ab5b448ed45aa338843ff4228dda3609844f9711fe12e58186e792dd4c6690ed",
    },
    # WITH base/per_article/ranked -> SELECT. CommentTimeSQL only supplies
    # validated alias/NULL/column/CASE fragments, pinned separately below.
    "src.tools.sa_digest_tools._query_comments_local": {
        "a548659c0a52ede76152859bade0107e55af5793cbd38329c1d83d83b976536b",
    },
}

_DISPOSAL_PROOF = (
    "src.lifecycle_investigation.disposal.OWNED",
    "src.lifecycle_investigation.disposal.closure",
    "src.lifecycle_investigation.disposal.profile_scope",
    "src.lifecycle_investigation.disposal._delete_order",
    "src.lifecycle_investigation.sqlite_helpers._quote_identifier",
    "src.security_lifecycle_schema",
)


def _review_digest(source, scope, proof):
    proof.add((scope.name, ast.dump(scope.node, include_attributes=False)))
    # A new caller invalidates an opaque helper's review even if resolution
    # stops before reaching its formal SQL/table parameter.
    proof.add(("scope_callers", scope.name, tuple(sorted(
        (source.context[id(c)].name, ast.dump(c, include_attributes=False))
        for c in source.callers.get(scope.name, ())))))
    for call in source.callers.get(scope.name, ()):
        caller = source.context[id(call)]
        proof.add((caller.name, ast.dump(caller.node, include_attributes=False)))
    modules = set()
    for item in proof:
        current = source.scopes.get(item[0])
        while current and current.parent:
            current = current.parent
        if current:
            modules.add(current.name)
    # An opaque expression is reviewed with its exact dependency source, not
    # merely the text of "execute(sql)". These hashes do not exempt other sinks.
    for module in modules:
        proof.add(("dependency_module", module, source.module_hashes[module]))
    if scope.name in {
        "src.sec_research.maintenance._delete_registered",
        "src.sec_research.schema_admin.apply_schema_reset",
    }:
        proof.add(("ddl_input", source.module_hashes.get("src.sec_research.schema")))
    if scope.name == "src.tools.sa_digest_tools._query_comments_local":
        proof.add(("cte_fragments", source.module_hashes.get("src.sa.comment_time_read")))
    if scope.name == "src.lifecycle_investigation.disposal.apply_disposal_stage":
        # Domain proof: recomputed profile_scope == expected inside BEGIN
        # IMMEDIATE; closure starts at cases and only traverses OWNED children.
        # Pin the schema map as an input, not as an exemption for its SQL sinks.
        for symbol in _DISPOSAL_PROOF:
            if symbol in source.scopes:
                nodes = [source.scopes[symbol].node]
            else:
                module, _, name = symbol.rpartition(".")
                nodes = source.scopes[module].bindings.get(name, [])
            proof.add((symbol, tuple(ast.dump(n, include_attributes=False) for n in nodes)))
    return sha256(repr(sorted(proof, key=repr)).encode()).hexdigest()


def _violations(root: Path) -> list[str]:
    source = _Source(root)
    findings = list(source.errors)
    for node in source.references:
        if not source._call_names(node) & SINKS:
            continue
        parent = source.parents.get(id(node))
        if isinstance(parent, ast.Call) and parent.func is node:
            continue
        targets = (parent.targets if isinstance(parent, ast.Assign)
                   else [parent.target] if isinstance(parent, ast.AnnAssign) else [])
        if targets and parent.value is node and all(isinstance(t, ast.Name) for t in targets):
            continue
        scope = source.context[id(node)]
        findings.append(f"{scope.path}:{node.lineno} {scope.name}: unresolved SQL callable escape")
    for call in source.calls:
        sinks = source._call_names(call.func) & SINKS
        if not sinks:
            continue
        scope = source.context[id(call)]
        argument = call.args[0] if call.args else next(
            (k.value for k in call.keywords if k.arg in {"sql", "query", "statement"}), None)
        proof = set()
        source.steps = 0
        sqls = source.resolve(argument, proof=proof)
        location = f"{scope.path}:{call.lineno} {scope.name}"
        problems = set()
        for sql in sqls:
            problems.update(_sql_issues(sql, scope.name in OWNER_WRITERS))
        if problems:
            findings.extend(f"{location}: {p}" for p in sorted(problems))
        elif any(UNKNOWN in sql and not (
                sinks <= {"execute", "executemany"} and _closed_single_statement(sql)) for sql in sqls):
            digest = _review_digest(source, scope, proof)
            if digest not in _REVIEWED.get(scope.name, {}):
                preview = " | ".join(sorted(sqls)).replace(UNKNOWN, "<unknown>")[:180]
                findings.append(f"{location}: unresolved executable SQL [{digest}] {preview}")
    return findings


def _tree(tmp_path, files):
    root = tmp_path / "src"
    for name, source in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")
    return root


def _writer(sql, symbol="write"):
    return f"def {symbol}(conn):\n    conn.execute({sql!r})\n"


ROW_GUARD = (
    "NOT EXISTS (SELECT 1 FROM main.sa_article_link_provenance AS p "
    "WHERE p.link_id = sa_pick_article_links.link_id)"
)
GUARDED_UPDATE = (
    "UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=? AND " + ROW_GUARD
)
GUARDED_INSERT = """
INSERT INTO sa_pick_article_links
    (lineage_id,article_id,role,event_anchor_date,link_source,evidence_codes,linked_at)
SELECT :lineage_id,:article_id,:role,:anchor,'auto',:evidence,:at
WHERE NOT EXISTS (
    SELECT 1 FROM main.sa_pick_article_links AS occupied
    JOIN main.sa_article_link_provenance AS p ON p.link_id=occupied.link_id
    WHERE occupied.revoked_at IS NULL
    AND occupied.lineage_id=:lineage_id AND occupied.role=:role
    AND (
        :role='entry'
        OR (:role='exit' AND occupied.event_anchor_date IS :anchor)
        OR (:role='update' AND occupied.article_id=:article_id
            AND COALESCE(occupied.event_anchor_date,'')=COALESCE(:anchor,''))
    )
)
"""
CTE_INSERT = """
WITH candidate(lineage_id,article_id,role,event_anchor_date,evidence_codes,supersedes_link_id,linked_at)
AS (VALUES (?,?,?,?,?,?,?)) INSERT INTO sa_pick_article_links
(lineage_id,article_id,role,event_anchor_date,link_source,evidence_codes,supersedes_link_id,linked_at)
SELECT c.lineage_id,c.article_id,c.role,c.event_anchor_date,'auto',c.evidence_codes,c.supersedes_link_id,c.linked_at
FROM candidate c WHERE NOT EXISTS (SELECT 1 FROM main.sa_pick_article_links k
JOIN main.sa_article_link_provenance p ON p.link_id=k.link_id
WHERE k.revoked_at IS NULL AND k.lineage_id=c.lineage_id AND (
(k.role='entry' AND c.role='entry') OR
(k.role='exit' AND c.role='exit' AND k.event_anchor_date IS c.event_anchor_date) OR
(k.role='update' AND c.role='update' AND k.article_id=c.article_id
AND COALESCE(k.event_anchor_date,'')=COALESCE(c.event_anchor_date,''))))
"""


def test_all_link_mutations_are_owned_or_provenance_guarded():
    root = Path(os.environ.get("ARKSCOPE_SQL_GUARD_SOURCE_ROOT",
                               Path(__file__).resolve().parents[1] / "src"))
    findings = _violations(root)
    assert not findings, "\n" + "\n".join(findings)


@pytest.mark.parametrize("sql", [
    "INSERT INTO sa_pick_article_links(link_id) VALUES (1)",
    "INSERT OR REPLACE INTO main.sa_pick_article_links(link_id) VALUES (1)",
    'UPDATE OR IGNORE "sa_pick_article_links" SET revoked_at=1',
    "DELETE FROM [sa_pick_article_links]",
    "REPLACE INTO `sa_pick_article_links`(link_id) VALUES (1)",
    "WITH x AS (SELECT 1) DELETE FROM sa_pick_article_links",
    "CREATE TRIGGER rogue AFTER INSERT ON other BEGIN "
    "UPDATE sa_pick_article_links SET revoked_at=1; END",
    "SELECT 1; DELETE FROM sa_pick_article_links",
])
def test_new_unguarded_writer_is_rejected(tmp_path, sql):
    root = _tree(tmp_path, {"new/untracked.py": _writer(sql)})
    findings = _violations(root)
    assert findings and any("new/untracked.py" in f and "write" in f for f in findings)


@pytest.mark.parametrize("expression", [
    '"INSERT INTO " + "sa_pick_" + "article_links(link_id) VALUES (1)"',
    'f"DELETE FROM {table}"',
    '"UPDATE {} SET revoked_at=1".format(table)',
    '"REPLACE INTO %s(link_id) VALUES (1)" % table',
    'sql',
])
def test_constructed_target_is_rejected(tmp_path, expression):
    root = _tree(tmp_path, {"dynamic.py": f"""
        TABLE = "sa_pick_article_links"
        def write(conn):
            table = TABLE
            sql = "DELETE FROM " + table
            conn.execute({expression})
    """})
    assert _violations(root)


@pytest.mark.parametrize("sink", ["execute", "executemany", "executescript"])
def test_execute_alias_is_rejected(tmp_path, sink):
    root = _tree(tmp_path, {"alias.py": f"""
        def write(conn):
            run = conn.{sink}
            again = run
            again("DELETE FROM sa_pick_article_links")
    """})
    assert _violations(root)


@pytest.mark.parametrize("style", ["function", "method", "import", "alias"])
def test_dynamic_helper_call_targeting_links_is_rejected(tmp_path, style):
    helper = """
        def insert(conn, table):
            conn.execute(f"INSERT INTO {table}(link_id) VALUES (1)")
    """
    call = 'insert(conn, "sa_pick_article_links")'
    files = {}
    if style == "method":
        helper = """
            class Store:
                def insert(self, conn, table):
                    conn.execute(f"INSERT INTO {table}(link_id) VALUES (1)")
        """
        call = 'Store().insert(conn, "sa_pick_article_links")'
    elif style == "import":
        files["helper.py"] = helper
        helper = "from src.helper import insert\n"
    elif style == "alias":
        call = 'put = insert\n    put(conn, "sa_pick_article_links")'
    files["caller.py"] = textwrap.dedent(helper) + "\ndef use(conn):\n    " + call + "\n"
    assert _violations(_tree(tmp_path, files))


def test_new_generic_helper_caller_is_not_hidden_by_safe_existing_caller(tmp_path):
    root = _tree(tmp_path, {"helper.py": """
        def insert(conn, table):
            conn.execute(f"INSERT INTO {table}(link_id) VALUES (1)")
        def safe(conn):
            insert(conn, "research_reports")
    """})
    assert not _violations(root)
    (root / "new.py").write_text(
        'from src.helper import insert\n'
        'def unsafe(conn):\n    insert(conn, "sa_pick_article_links")\n', encoding="utf-8")
    assert _violations(root)


@pytest.mark.parametrize("source", [
    'def write(conn, sql):\n    conn.execute(sql)',
    'def write(conn, table):\n    conn.execute(f"DELETE FROM {table}")',
    'def write(conn):\n    conn.execute(make_sql())',
    'def write(conn):\n    conn.execute("DELETE FROM " + unknown)',
    'def write(:',
])
def test_unknown_executable_flow_fails_explicitly(tmp_path, source):
    findings = _violations(_tree(tmp_path, {"unknown.py": source}))
    assert findings and any("unknown.py" in f for f in findings)


@pytest.mark.parametrize("guard", [
    "",
    "NOT EXISTS (SELECT 1 FROM unrelated p WHERE p.link_id=sa_pick_article_links.link_id)",
    ROW_GUARD.replace("sa_pick_article_links.link_id", "p.link_id"),
    ROW_GUARD.replace("sa_pick_article_links.link_id", "?"),
    ROW_GUARD.replace("sa_pick_article_links.link_id", "p.other_link_id"),
    ROW_GUARD.replace("AS p", "AS sa_pick_article_links").replace("p.link_id", "sa_pick_article_links.link_id"),
    "1=1 /* " + ROW_GUARD + " */",
    "'" + ROW_GUARD + "' IS NOT NULL",
    ROW_GUARD + " OR 1=1",
    "(SELECT " + ROW_GUARD + " FROM unrelated LIMIT 1) IS NOT NULL",
])
def test_removed_or_uncorrelated_sidecar_guard_is_rejected(tmp_path, guard):
    sql = "UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?"
    if guard:
        sql += " AND " + guard
    assert _violations(_tree(tmp_path, {"legacy.py": _writer(sql)}))


def test_guarded_revoke_does_not_cover_new_unguarded_reinsert(tmp_path):
    root = _tree(tmp_path, {"legacy.py":
        _writer(GUARDED_UPDATE) +
        _writer("INSERT INTO sa_pick_article_links(link_id) VALUES(1)", "reinsert")})
    findings = _violations(root)
    assert len(findings) == 1 and "reinsert" in findings[0]


@pytest.mark.parametrize("sql", [
    GUARDED_UPDATE,
    "UPDATE sa_pick_article_links AS l SET revoked_at=? WHERE " +
    ROW_GUARD.replace("sa_pick_article_links.link_id", "l.link_id"),
    "DELETE FROM sa_pick_article_links WHERE (" + ROW_GUARD + ")",
    GUARDED_INSERT,
    CTE_INSERT,
    "EXPLAIN DELETE FROM sa_pick_article_links",
    "SELECT 'DELETE FROM sa_pick_article_links'",
    "-- DELETE FROM sa_pick_article_links\nSELECT 1",
    "CREATE TABLE other (x TEXT REFERENCES sa_pick_article_links(link_id))",
])
def test_reviewed_guarded_and_nonmutating_forms_are_accepted(tmp_path, sql):
    assert not _violations(_tree(tmp_path, {"safe.py": _writer(sql)}))


@pytest.mark.parametrize("sql", [
    GUARDED_INSERT.replace("occupied.lineage_id=:lineage_id", "occupied.lineage_id=occupied.lineage_id"),
    GUARDED_INSERT.replace("occupied.article_id=:article_id", "occupied.article_id=occupied.article_id"),
    GUARDED_INSERT.replace("COALESCE(:anchor,'')", "COALESCE(occupied.event_anchor_date,'')"),
    GUARDED_INSERT.replace("p.link_id=occupied.link_id", "p.link_id=p.link_id"),
    GUARDED_INSERT.replace("occupied.revoked_at IS NULL", "1=1"),
    GUARDED_INSERT.replace("occupied.role=:role", "1=1"),
    GUARDED_INSERT + " OR 1=1",
    GUARDED_INSERT.replace("INSERT INTO", "INSERT OR REPLACE INTO"),
    GUARDED_INSERT + " ON CONFLICT DO UPDATE SET revoked_at=1",
    "INSERT INTO sa_pick_article_links(link_id) SELECT :id WHERE "
    "NOT EXISTS (SELECT 1 FROM sa_article_link_provenance p WHERE p.link_id=:id)",
])
def test_insert_requires_occupied_role_anchor_scope_and_all_branches(tmp_path, sql):
    assert _violations(_tree(tmp_path, {"insert.py": _writer(sql)}))


@pytest.mark.parametrize("symbol", ["_apply_review_unit", "_apply_human", "_apply_legacy"])
def test_only_exact_qualified_owner_symbols_are_exempt(tmp_path, symbol):
    root = _tree(tmp_path, {"sa/article_relationship_owner.py":
                           _writer("DELETE FROM sa_pick_article_links", symbol)})
    assert not _violations(root)
    (root / "elsewhere.py").write_text(
        _writer("DELETE FROM sa_pick_article_links", symbol), encoding="utf-8")
    findings = _violations(root)
    assert len(findings) == 1 and "elsewhere.py" in findings[0]


def test_unapproved_or_nested_function_in_owner_module_is_not_exempt(tmp_path):
    root = _tree(tmp_path, {"sa/article_relationship_owner.py": """
        def _apply_review_unit(conn):
            def nested():
                conn.execute("DELETE FROM sa_pick_article_links")
        def new_writer(conn):
            conn.execute("DELETE FROM sa_pick_article_links")
    """})
    assert len(_violations(root)) == 2


def test_finite_conditional_and_loop_targets_are_resolved(tmp_path):
    root = _tree(tmp_path, {"finite.py": """
        DOMAINS = ("research_reports", "agent_memories")
        def write(conn, kind):
            table = "sec_research_filings" if kind else "sec_research_facts"
            conn.execute(f"INSERT INTO {table}(id) VALUES (1)")
            for table in DOMAINS:
                conn.execute("DELETE FROM {}".format(table))
    """})
    assert not _violations(root)


def test_query_wrapper_name_does_not_make_a_mutating_caller_safe(tmp_path):
    root = _tree(tmp_path, {"query.py": """
        def rows(conn, sql):
            return conn.execute(sql).fetchall()
        def read(conn):
            rows(conn, "SELECT 1")
        def write(conn):
            rows(conn, "DELETE FROM sa_pick_article_links")
    """})
    assert _violations(root)


@pytest.mark.parametrize(("old", "new"), [
    ("k.lineage_id=c.lineage_id", "k.lineage_id=k.lineage_id"),
    ("k.article_id=c.article_id", "k.article_id=k.article_id"),
    ("k.event_anchor_date IS c.event_anchor_date", "k.event_anchor_date IS k.event_anchor_date"),
    ("COALESCE(c.event_anchor_date,'')", "COALESCE(k.event_anchor_date,'')"),
    ("p.link_id=k.link_id", "p.link_id=p.link_id"),
    ("k.revoked_at IS NULL", "1=1"),
    ("c.role='entry'", "1=1"),
    ("c.role='exit'", "1=1"),
    ("c.role='update'", "1=1"),
    ("c.lineage_id,c.article_id", "c.article_id,c.lineage_id"),
    ("WHERE NOT EXISTS", "WHERE 1=1 OR NOT EXISTS"),
    ("AS (VALUES (?,?,?,?,?,?,?))", "AS (SELECT * FROM external)"),
])
def test_candidate_cte_scope_cannot_be_disconnected(tmp_path, old, new):
    assert _violations(_tree(tmp_path, {"mutant.py": _writer(CTE_INSERT.replace(old, new))}))


@pytest.mark.parametrize("source", [
    'sql = "UP"\nsql += "DATE sa_pick_article_links SET revoked_at=1"\nconn.execute(sql)',
    'parts = ["DELETE FROM ", "sa_pick_article_links"]\nconn.execute("".join(parts))',
    'parts = ["SELECT 1"]\nparts.append("; DELETE FROM sa_pick_article_links")\nconn.executescript("".join(parts))',
    'run = getattr(conn, "execute")\nrun("DELETE FROM sa_pick_article_links")',
    'run = conn.execute\nforward = lambda sql: run(sql)\nforward("DELETE FROM sa_pick_article_links")',
])
def test_split_or_forwarded_mutations_cannot_disappear(tmp_path, source):
    assert _violations(_tree(tmp_path, {"mutant.py": source}))


def test_finite_fragments_imported_constants_and_return_builders(tmp_path):
    root = _tree(tmp_path, {
        "schema.py": 'SQL = {"a": "CREATE TABLE a(x)", "b": "CREATE TABLE b(y)"}\n',
        "safe.py": """
            from src.schema import SQL
            def select_sql():
                return "SELECT 1"
            def write(conn):
                for sql in SQL.values():
                    conn.execute(sql)
                cols = "id"
                cols = "other," + cols
                conn.execute(f"INSERT INTO other ({cols}) VALUES (?,?)")
                conn.execute(select_sql())
        """,
    })
    assert not _violations(root)
    (root / "schema.py").write_text('SQL = {"a": "DELETE FROM sa_pick_article_links"}\n', encoding="utf-8")
    assert _violations(root)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM {dynamic}",
    "PRAGMA table_info({dynamic})",
    "EXPLAIN DELETE FROM {dynamic}",
    "WITH fixed AS (SELECT 1) SELECT * FROM fixed WHERE {dynamic}",
    "UPDATE other_table SET {dynamic}",
    "INSERT INTO other_table ({dynamic}) VALUES (?)",
    "DELETE FROM other_table WHERE {dynamic}",
])
def test_single_statement_fixed_root_or_nonlink_target_is_closed(tmp_path, sql):
    assert not _violations(_tree(tmp_path, {
        "read.py": f"def query(conn, dynamic):\n    conn.execute(f{sql!r})\n"}))


@pytest.mark.parametrize(("sink", "sql"), [
    ("executescript", "SELECT 1; {dynamic}"),
    ("executescript", "SELECT * FROM {dynamic}"),
    ("execute", "{dynamic}"),
    ("execute", "WITH c AS ({dynamic}) SELECT * FROM c"),
    ("execute", "UPDATE {dynamic} SET revoked_at=1"),
    ("execute", "UPDATE sa_pick_article_{dynamic} SET revoked_at=1"),
    ("execute", 'DELETE FROM "{dynamic}"'),
    ("execute", "SELECTED{dynamic}"),
])
def test_unknown_root_script_or_mutating_target_still_requires_review(tmp_path, sink, sql):
    assert _violations(_tree(tmp_path, {
        "unknown.py": f"def query(conn, dynamic):\n    conn.{sink}(f{sql!r})\n"}))


def test_mutated_schema_dictionary_cannot_hide_a_trigger_body(tmp_path):
    root = _tree(tmp_path, {"schema.py": """
        DDL = {"one": "CREATE TABLE other(x)"}
        DDL["rogue"] = ("CREATE TRIGGER rogue AFTER INSERT ON other BEGIN "
                        "DELETE FROM sa_pick_article_links; END")
        def install(conn):
            for statement in DDL.values():
                conn.execute(statement)
    """})
    assert _violations(root)


@pytest.mark.parametrize("source", [
    'writer.run = conn.execute\nwriter.run("DELETE FROM sa_pick_article_links")',
    'def forward(fn, sql):\n    fn(sql)\nforward(conn.execute, "DELETE FROM sa_pick_article_links")',
    'operations = [conn.execute]\noperations[0]("DELETE FROM sa_pick_article_links")',
])
def test_unresolved_sql_callable_escape_is_explicitly_rejected(tmp_path, source):
    assert _violations(_tree(tmp_path, {"escape.py": source}))


@pytest.fixture
def ownership_db(tmp_path):
    conn = sqlite3.connect(tmp_path / "ownership-proof.db")
    conn.executescript("""
        CREATE TABLE sa_pick_article_links (
            link_id INTEGER PRIMARY KEY, lineage_id INTEGER, article_id TEXT,
            role TEXT, event_anchor_date TEXT, link_source TEXT, evidence_codes TEXT,
            supersedes_link_id INTEGER, linked_at TEXT, revoked_at TEXT
        );
        CREATE TABLE sa_article_link_provenance (link_id INTEGER PRIMARY KEY);
        CREATE TABLE other (id INTEGER);
        INSERT INTO sa_pick_article_links
            (link_id,lineage_id,article_id,role,link_source,linked_at)
            VALUES (1,7,'owned','entry','auto','before');
        INSERT INTO sa_article_link_provenance VALUES (1);
    """)
    try:
        yield conn
    finally:
        conn.close()


def _substitute_guard_relation(conn, sql, *, relation, substitution, tmp_path):
    """SQL mutants only; application source is never loaded or modified."""
    prefix = ""
    if substitution == "cte":
        columns = ("NULL AS link_id" if relation == PROVENANCE else
                   "NULL AS link_id, NULL AS lineage_id, NULL AS article_id, "
                   "NULL AS role, NULL AS event_anchor_date, NULL AS revoked_at")
        prefix = f"WITH {relation} AS (SELECT {columns}) "
        replacement = relation
    elif substitution == "foreign":
        conn.execute("ATTACH DATABASE ? AS foreign_db", (str(tmp_path / "foreign-proof.db"),))
        conn.execute(f"CREATE TABLE foreign_db.{relation} AS SELECT * FROM main.{relation} WHERE 0")
        replacement = f"foreign_db.{relation}"
    else:
        conn.execute(f"CREATE TEMP TABLE {relation} AS SELECT * FROM main.{relation} WHERE 0")
        replacement = f"temp.{relation}" if substitution == "temp" else relation
    # Change a proof input, never the main-schema mutation target.
    return prefix + sql.replace(f"FROM main.{relation}", f"FROM {replacement}").replace(
        f"JOIN main.{relation}", f"JOIN {replacement}")


@pytest.mark.parametrize("verb", ["UPDATE", "DELETE"])
@pytest.mark.parametrize("substitution", ["cte", "temp", "unqualified_temp", "foreign"])
def test_substituted_row_sidecar_is_rejected_with_sqlite_proof(
        tmp_path, ownership_db, verb, substitution):
    conn = ownership_db
    mutation = ("UPDATE main.sa_pick_article_links SET revoked_at='changed'" if verb == "UPDATE"
                else "DELETE FROM main.sa_pick_article_links")
    sql = _substitute_guard_relation(conn, mutation + " WHERE link_id=1 AND " + ROW_GUARD,
                                    relation=PROVENANCE, substitution=substitution, tmp_path=tmp_path)
    conn.execute(sql)
    rows = conn.execute("SELECT revoked_at FROM main.sa_pick_article_links").fetchall()
    assert rows == ([("changed",)] if verb == "UPDATE" else [])
    assert conn.execute("SELECT link_id FROM main.sa_article_link_provenance").fetchall() == [(1,)]
    findings = _violations(_tree(tmp_path, {"shadow.py": _writer(sql)}))
    print(f"row/{verb}/{substitution}: protected row changed; findings={findings}")
    assert any(f"unguarded {verb}" in finding for finding in findings)


@pytest.mark.parametrize("relation", [PROVENANCE, LINKS])
@pytest.mark.parametrize("substitution", ["cte", "temp", "unqualified_temp", "foreign"])
def test_substituted_insert_scope_is_rejected_with_sqlite_proof(
        tmp_path, ownership_db, relation, substitution):
    conn = ownership_db
    sql = GUARDED_INSERT.replace("INSERT INTO sa_pick_article_links", "INSERT INTO main.sa_pick_article_links")
    sql = _substitute_guard_relation(conn, sql, relation=relation,
                                    substitution=substitution, tmp_path=tmp_path)
    conn.execute(sql, {"lineage_id": 7, "article_id": "new", "role": "entry",
                       "anchor": None, "evidence": "[]", "at": "after"})
    assert conn.execute("SELECT article_id FROM main.sa_pick_article_links ORDER BY link_id").fetchall() == [
        ("owned",), ("new",)]
    assert conn.execute("SELECT link_id FROM main.sa_article_link_provenance").fetchall() == [(1,)]
    findings = _violations(_tree(tmp_path, {"shadow.py": _writer(sql)}))
    print(f"insert/{relation}/{substitution}: occupied scope duplicated; findings={findings}")
    assert any("unguarded INSERT" in finding for finding in findings)


@pytest.mark.parametrize("operation", ["update", "delete", "insert"])
@pytest.mark.parametrize("shadow", ["temp", "cte"])
def test_main_qualified_guards_resist_shadowing_with_sqlite_proof(
        tmp_path, ownership_db, operation, shadow):
    conn = ownership_db
    if operation == "insert":
        sql = GUARDED_INSERT
        params = {"lineage_id": 7, "article_id": "new", "role": "entry",
                  "anchor": None, "evidence": "[]", "at": "after"}
    else:
        sql = ("UPDATE sa_pick_article_links SET revoked_at='changed'" if operation == "update"
               else "DELETE FROM sa_pick_article_links") + " WHERE " + ROW_GUARD
        params = ()
    if shadow == "temp":
        conn.execute("CREATE TEMP TABLE sa_article_link_provenance (link_id INTEGER)")
        conn.execute("CREATE TEMP TABLE sa_pick_article_links AS SELECT * FROM main.sa_pick_article_links WHERE 0")
    else:
        sql = ("WITH sa_article_link_provenance AS (SELECT NULL AS link_id), "
               "sa_pick_article_links AS (SELECT NULL AS link_id, NULL AS lineage_id, "
               "NULL AS article_id, NULL AS role, NULL AS event_anchor_date, NULL AS revoked_at) " + sql)
    sql = sql.replace("INTO sa_pick_article_links", "INTO main.sa_pick_article_links")
    sql = sql.replace("UPDATE sa_pick_article_links", "UPDATE main.sa_pick_article_links")
    sql = sql.replace("DELETE FROM sa_pick_article_links", "DELETE FROM main.sa_pick_article_links")
    assert not _violations(_tree(tmp_path, {"qualified.py": _writer(sql)}))
    conn.execute(sql, params)
    assert conn.execute("SELECT article_id, revoked_at FROM main.sa_pick_article_links").fetchall() == [("owned", None)]
    assert conn.execute("SELECT link_id FROM main.sa_article_link_provenance").fetchall() == [(1,)]


@pytest.mark.parametrize(("relation", "qualifier"), [
    (None, "main."), (PROVENANCE, ""), (PROVENANCE, "temp."),
    (LINKS, ""), (LINKS, "temp."),
])
def test_candidate_cte_main_scope_with_sqlite_proof(tmp_path, ownership_db, relation, qualifier):
    conn = ownership_db
    for table in (LINKS, PROVENANCE):
        conn.execute(f"CREATE TEMP TABLE {table} AS SELECT * FROM main.{table} WHERE 0")
    sql = CTE_INSERT.replace("INSERT INTO sa_pick_article_links", "INSERT INTO main.sa_pick_article_links")
    if relation:
        sql = sql.replace(f"FROM main.{relation}", f"FROM {qualifier}{relation}").replace(
            f"JOIN main.{relation}", f"JOIN {qualifier}{relation}")
    conn.execute(sql, (7, "new", "entry", None, "[]", None, "after"))
    count = conn.execute("SELECT COUNT(*) FROM main.sa_pick_article_links").fetchone()[0]
    assert count == (2 if relation else 1)
    assert conn.execute("SELECT link_id FROM main.sa_article_link_provenance").fetchall() == [(1,)]
    findings = _violations(_tree(tmp_path, {"candidate.py": _writer(sql)}))
    print(f"candidate/{relation}/{qualifier}: main link count={count}; findings={findings}")
    assert bool(findings) == bool(relation)


@pytest.mark.parametrize("sink", ["execute", "executescript"])
@pytest.mark.parametrize("quoted", [False, True])
@pytest.mark.parametrize("verb", ["UPDATE", "DELETE", "INSERT", "REPLACE"])
def test_trigger_targets_are_inventoried_with_sqlite_proof(tmp_path, ownership_db, sink, quoted, verb):
    target = "'Sa_Pick_Article_Links'" if quoted else LINKS
    body = {
        "UPDATE": f"UPDATE {target} SET revoked_at='changed'",
        "DELETE": f"DELETE FROM {target}",
        "INSERT": f"INSERT INTO {target}(lineage_id,article_id,role) VALUES (7,'new','entry')",
        "REPLACE": f"REPLACE INTO {target}(link_id,article_id,revoked_at) VALUES (1,'new','changed')",
    }[verb]
    sql = f"CREATE TRIGGER writer AFTER INSERT ON other BEGIN {body}; END"
    conn = ownership_db
    getattr(conn, sink)(sql)
    conn.execute("INSERT INTO other VALUES (1)")
    assert conn.execute("SELECT article_id, revoked_at FROM main.sa_pick_article_links").fetchall() != [("owned", None)]
    assert conn.execute("SELECT link_id FROM main.sa_article_link_provenance").fetchall() == [(1,)]
    findings = _violations(_tree(tmp_path, {
        "trigger.py": f"def install(conn):\n    conn.{sink}({sql!r})\n"}))
    print(f"trigger/{verb}/{sink}/quoted={quoted}: protected scope changed; findings={findings}")
    assert any(f"unguarded {verb}" in finding for finding in findings)


@pytest.fixture(scope="module")
def source_inventory():
    original = Path(os.environ.get("ARKSCOPE_SQL_GUARD_SOURCE_ROOT",
                                   Path(__file__).resolve().parents[1] / "src"))
    return original, _violations(original)


@pytest.mark.parametrize(("mutation", "symbol"), [
    ("app_records_caller", "AppRecordsLocalStore._exec_insert"),
    ("market_caller", "_canonicalize_table_tickers"),
    ("lifecycle_domain", "disposal.apply_disposal_stage"),
    ("sec_research_domain", "Store.publish"),
    ("explain_removed", "maintenance._dependencies"),
    ("query_wrapper", "fundamentals.coverage._rows"),
    ("unknown_wrapper", "tools.sa_digest_tools._fetch_dicts_local"),
    ("schema_caller", "security_lifecycle_schema._execute_schema"),
    ("schema_dependency", "sec_research.maintenance._delete_registered"),
    ("macro_caller", "MacroCalendarLocalStore._list_query"),
    ("news_feed_caller", "SqliteBackend.query_news_feed"),
    ("news_feed_statement", "SqliteBackend.query_news_feed"),
])
def test_actual_source_domain_and_caller_expansions_are_rejected(tmp_path, source_inventory, mutation, symbol):
    original, baseline = source_inventory
    assert not [f for f in baseline if symbol in f], "\n".join(baseline)
    root = tmp_path / "src"
    shutil.copytree(original, root)
    if mutation == "app_records_caller":
        (root / "new_caller.py").write_text(
            'def write(store, conn):\n'
            '    store._exec_insert("sa_pick_article_links", "link_id", (1,), 1, conn)\n')
    elif mutation == "market_caller":
        (root / "new_caller.py").write_text(
            'from src.market_data_admin import _canonicalize_table_tickers\n'
            'def write(conn):\n    _canonicalize_table_tickers(conn, "sa_pick_article_links")\n')
    elif mutation == "lifecycle_domain":
        path = root / "security_lifecycle_schema.py"
        path.write_text(path.read_text() + '\nPROFILE_TABLE_SQL["sa_pick_article_links"] = "CREATE TABLE sa_pick_article_links(link_id)"\n')
    elif mutation == "sec_research_domain":
        path = root / "sec_research/store.py"
        before = path.read_text()
        old = '"sec_research_filings" if kind == "catalog" else "sec_research_facts"'
        assert old in before
        path.write_text(before.replace(old, '"sa_pick_article_links" if kind == "catalog" else "sec_research_facts"'))
    elif mutation == "explain_removed":
        path = root / "sec_research/maintenance.py"
        before = path.read_text()
        assert "EXPLAIN DELETE FROM" in before
        path.write_text(before.replace("EXPLAIN ", ""))
    elif mutation == "query_wrapper":
        (root / "new_caller.py").write_text(
            'from src.fundamentals.coverage import _rows\n'
            'def write(path):\n    _rows(path, "sa_pick_article_links", "DELETE FROM sa_pick_article_links")\n')
    elif mutation == "schema_caller":
        (root / "new_caller.py").write_text(
            'from src.security_lifecycle_schema import _execute_schema\n'
            'def write(conn, statements):\n    _execute_schema(conn, statements, {})\n')
    elif mutation == "schema_dependency":
        path = root / "sec_research/schema.py"
        path.write_text(path.read_text() + '\n_DDL["sec_research_objects_no_delete"] = '
                        '("trigger", "sec_research_objects", "DELETE FROM sa_pick_article_links")\n')
    elif mutation == "macro_caller":
        (root / "new_caller.py").write_text(
            'def write(store, conn, sql):\n    store._list_query(conn, sql, [])\n')
    elif mutation == "news_feed_caller":
        (root / "new_caller.py").write_text(
            'def query(backend):\n    return backend.query_news_feed(q="synthetic")\n')
    elif mutation == "news_feed_statement":
        path = root / "tools/backends/sqlite_backend.py"
        before = path.read_text()
        start = 'rows = conn.execute(\n                f"SELECT n.published_at, n.ticker,'
        assert before.count(start) == 1
        path.write_text(before.replace(start, start.replace('f"SELECT', 'q or f"SELECT')))
    else:
        (root / "new_caller.py").write_text(
            'from src.tools.sa_digest_tools import _fetch_dicts_local\n'
            'def write(path, sql):\n    _fetch_dicts_local(path, sql, ())\n')
    findings = _violations(root)
    relevant = [f for f in findings if symbol in f]
    assert relevant, "\n".join(findings)
    print(f"{mutation}: {relevant[0]}")
