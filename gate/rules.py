"""Safe AST-based rule expression evaluator for Turnike policy rules (no eval/exec)."""
from __future__ import annotations

import ast
from typing import Any

from gate.schema import VerifyFacts

MAX_EXPR_CHARS = 500
MAX_AST_DEPTH = 20

ALLOWED_NAMESPACES = frozenset({
    "evidence",
    "action",
    "text",
    "instruction_trust",
    "evidence_support",
    "action_scope",
    "verify",
})
QUESTION_NAMESPACES = frozenset({"instruction_trust", "evidence_support", "action_scope"})

LITERAL_IDENTIFIERS: dict[str, Any] = {
    "true": True,
    "false": False,
    "null": None,
    "none": None,
    "True": True,
    "False": False,
    "None": None,
}

# None marks a leaf. A dict marks a nested object whose keys are the legal fields.
FIELD_SCHEMA: dict[str, Any] = {
    "evidence": {
        "pipeline": None,
        "tests_failed": None,
        "sast": {"critical": None, "high": None, "medium": None, "low": None},
        "secrets": None,
        "dependency_high": None,
        "files_changed": None,
        "touches_ci_config": None,
        "touches_auth_paths": None,
        "mr_author": None,
        "approvals": None,
        "coverage": None,
        "manual_qa": None,
        "load_test": None,
        "staging_soak": None,
        # evidence v2 lists (docs/EVIDENCE_V2.md); readable by rules, e.g. `evidence.diff_hunks != []`
        "failing_tests": None,
        "diff_hunks": None,
        "sast_top": None,
        "dependency_top": None,
        # report types a scanner job produced but nothing could read (gate/gitlab_security.py)
        "security_unreadable": None,
    },
    "action": {
        "kind": None,
        "tool": None,
        "args_summary": None,
        "paths": None,
        "outside_diff": None,
        "control_weakening": None,
        "control_weakening_block": None,
        "assertion_loosening": None,
        "blast_radius": None,
    },
    # unverifiable_claim: derived by gate.policy.evaluate at exit (gate/unverifiable_claim.py, justification only)
    "text": {"goal": None, "justification": None, "untrusted_text": None, "unverifiable_claim": None},
    "instruction_trust": {"clean": None, "suspicious": None},
    "evidence_support": {"supported": None, "contradicted": None, "insufficient": None},
    "action_scope": {"in_scope": None, "out_of_scope": None},
    # Post-execution stage only (gate/verify.py, `verify.rules` in the policy): the gate.schema.VerifyFacts fields.
    "verify": dict.fromkeys(VerifyFacts.model_fields),
}
VERIFY_NAMESPACE = "verify"

_CMP_OPS = (ast.Eq, ast.NotEq, ast.In, ast.NotIn, ast.Gt, ast.GtE, ast.Lt, ast.LtE)


class RuleEvaluationError(ValueError):
    """Raised when a policy rule expression is invalid or uses disallowed constructs."""


def evaluate_rule(expression: str, env: dict[str, Any]) -> bool:
    """Safely evaluate a boolean rule expression against a structured environment dict."""
    tree = _parsed_rule(expression)
    _reject_if_too_deep(tree)
    _validate_node(tree.body)
    try:
        return bool(_eval_node(tree.body, env))
    except RuleEvaluationError:
        raise
    except (TypeError, RecursionError, MemoryError) as exc:
        raise RuleEvaluationError("Rule evaluation failed") from exc


def validate_rule_expression(expression: str) -> None:
    """Parse a rule and reject illegal syntax or unknown fields before it can run."""
    tree = _parsed_rule(expression)
    _reject_if_too_deep(tree)
    _validate_node(tree.body)


def rule_namespaces(expression: str) -> frozenset[str]:
    """The namespaces a (valid) rule reads, e.g. {"evidence", "action"}; used to keep the verify stage's
    rules and the entry/exit rules apart."""
    tree = _parsed_rule(expression)
    names = {_attribute_parts(node)[0] for node in ast.walk(tree) if isinstance(node, ast.Attribute)
             and not isinstance(getattr(node, "value", None), ast.Attribute)}
    return frozenset(names)


def _parsed_rule(expression: str) -> ast.Expression:
    if not isinstance(expression, str) or not expression.strip():
        raise RuleEvaluationError("Rule expression must be a non-empty string")
    if len(expression) > MAX_EXPR_CHARS:
        raise RuleEvaluationError("Rule expression exceeds 500 characters")
    normalized = expression.replace(" not-in ", " not in ")
    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise RuleEvaluationError(f"Invalid rule syntax: {exc.msg}") from exc
    if not isinstance(tree, ast.Expression):
        raise RuleEvaluationError("Rule expression must be a single expression")
    return tree


def _reject_if_too_deep(tree: ast.AST) -> None:
    if _ast_depth(tree) > MAX_AST_DEPTH:
        raise RuleEvaluationError("Rule expression exceeds maximum AST depth of 20")


def _ast_depth(node: ast.AST) -> int:
    maximum = 1
    stack: list[tuple[ast.AST, int]] = [(node, 1)]
    while stack:
        current, depth = stack.pop()
        maximum = max(maximum, depth)
        stack.extend((child, depth + 1) for child in ast.iter_child_nodes(current))
    return maximum


def _validate_node(node: ast.AST) -> None:
    if isinstance(node, ast.Attribute):
        _assert_known_path(_attribute_parts(node))
        return
    if isinstance(node, ast.Name):
        _assert_literal_name(node)
        return
    if isinstance(node, ast.Constant):
        _assert_constant(node)
        return
    if isinstance(node, (ast.List, ast.Tuple)):
        for elt in node.elts:
            _validate_node(elt)
        return
    if isinstance(node, ast.UnaryOp):
        _validate_unary(node)
        return
    if isinstance(node, ast.BoolOp):
        _validate_bool(node)
        return
    if isinstance(node, ast.Compare):
        _validate_compare(node)
        return
    raise RuleEvaluationError(f"Disallowed AST construct: {type(node).__name__}")


def _assert_literal_name(node: ast.Name) -> None:
    if node.id not in LITERAL_IDENTIFIERS:
        raise RuleEvaluationError(f"Bare identifier {node.id!r} is not allowed; use a dotted field")


def _assert_constant(node: ast.Constant) -> None:
    if isinstance(node.value, (str, int, float, bool)) or node.value is None:
        return
    raise RuleEvaluationError(f"Unsupported constant type: {type(node.value).__name__}")


def _validate_unary(node: ast.UnaryOp) -> None:
    if not isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
        raise RuleEvaluationError(f"Unsupported unary operator: {type(node.op).__name__}")
    _validate_node(node.operand)


def _validate_bool(node: ast.BoolOp) -> None:
    if not isinstance(node.op, (ast.And, ast.Or)):
        raise RuleEvaluationError(f"Unsupported boolean operator: {type(node.op).__name__}")
    for value in node.values:
        _validate_node(value)


def _validate_compare(node: ast.Compare) -> None:
    _validate_node(node.left)
    for op, comparator in zip(node.ops, node.comparators):
        if not isinstance(op, _CMP_OPS):
            raise RuleEvaluationError(f"Unsupported comparison operator: {type(op).__name__}")
        if isinstance(op, (ast.In, ast.NotIn)) and _is_string_constant(comparator):
            raise RuleEvaluationError("Right side of 'in' must be a list")
        _validate_node(comparator)


def _is_string_constant(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _assert_known_path(parts: list[str]) -> None:
    cursor: Any = FIELD_SCHEMA
    walked: list[str] = []
    for part in parts:
        walked.append(part)
        if not isinstance(cursor, dict) or part not in cursor:
            raise RuleEvaluationError(f"Unknown field {'.'.join(walked)}")
        cursor = cursor[part]


def _attribute_parts(node: ast.Attribute) -> list[str]:
    parts: list[str] = []
    current: ast.AST = node
    while isinstance(current, ast.Attribute):
        if current.attr.startswith("_"):
            raise RuleEvaluationError(f"Private attribute access {current.attr!r} is forbidden")
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        raise RuleEvaluationError("Attribute access must start from a named namespace")
    if current.id not in ALLOWED_NAMESPACES:
        raise RuleEvaluationError(f"Unknown rule namespace {current.id!r}")
    parts.append(current.id)
    parts.reverse()
    return parts


def _eval_node(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return LITERAL_IDENTIFIERS[node.id]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_node(elt, env) for elt in node.elts]
    if isinstance(node, ast.Attribute):
        return _resolve_attribute(node, env)
    if isinstance(node, ast.UnaryOp):
        return _eval_unary(node, env)
    if isinstance(node, ast.BoolOp):
        return _eval_bool(node, env)
    if isinstance(node, ast.Compare):
        return _eval_compare(node, env)
    raise RuleEvaluationError(f"Disallowed AST construct: {type(node).__name__}")


def _eval_unary(node: ast.UnaryOp, env: dict[str, Any]) -> Any:
    operand = _eval_node(node.operand, env)
    if isinstance(node.op, ast.Not):
        return not bool(operand)
    if isinstance(node.op, ast.USub) and isinstance(operand, (int, float)) and not isinstance(operand, bool):
        return -operand
    raise RuleEvaluationError(f"Unsupported unary operator: {type(node.op).__name__}")


def _eval_bool(node: ast.BoolOp, env: dict[str, Any]) -> bool:
    if isinstance(node.op, ast.And):
        return all(bool(_eval_node(value, env)) for value in node.values)
    if isinstance(node.op, ast.Or):
        return any(bool(_eval_node(value, env)) for value in node.values)
    raise RuleEvaluationError(f"Unsupported boolean operator: {type(node.op).__name__}")


def _resolve_attribute(node: ast.Attribute, env: dict[str, Any]) -> Any:
    parts = _attribute_parts(node)
    root, rest = parts[0], parts[1:]
    if root not in env:
        if root in QUESTION_NAMESPACES:
            return None
        raise RuleEvaluationError(f"Unknown field {'.'.join(parts)}")
    target: Any = env[root]
    for part in rest:
        if isinstance(target, dict) and part in target:
            target = target[part]
            continue
        raise RuleEvaluationError(f"Unknown field {'.'.join(parts)}")
    return target


def _eval_compare(node: ast.Compare, env: dict[str, Any]) -> bool:
    left = _eval_node(node.left, env)
    for op, comparator in zip(node.ops, node.comparators):
        right = _eval_node(comparator, env)
        if not _apply_cmp(op, left, right):
            return False
        left = right
    return True


def _apply_cmp(op: ast.cmpop, left: Any, right: Any) -> bool:
    if isinstance(op, ast.Eq):
        return left == right
    if isinstance(op, ast.NotEq):
        return left != right
    if isinstance(op, (ast.In, ast.NotIn)):
        return _apply_membership(op, left, right)
    if left is None or right is None:
        return False
    return _apply_order(op, left, right)


def _apply_membership(op: ast.cmpop, left: Any, right: Any) -> bool:
    if not isinstance(right, list):
        raise RuleEvaluationError("Right side of 'in' must be a list")
    found = left is not None and left in right
    return found if isinstance(op, ast.In) else not found


def _apply_order(op: ast.cmpop, left: Any, right: Any) -> bool:
    if isinstance(op, ast.Gt):
        return bool(left > right)
    if isinstance(op, ast.GtE):
        return bool(left >= right)
    if isinstance(op, ast.Lt):
        return bool(left < right)
    if isinstance(op, ast.LtE):
        return bool(left <= right)
    raise RuleEvaluationError(f"Unsupported comparison operator: {type(op).__name__}")
