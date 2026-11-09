"""Validation errors as plain sentences, for the dashboard banner and for Claude.

Pydantic says "commands.0.add_clip.in: Input should be greater than or equal to 0";
this says "Command 1 (add_clip): in must be 0 or more".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def _value(ctx: Mapping[str, Any], key: str) -> str:
    v = ctx.get(key)
    return f"{v:g}" if isinstance(v, float) else str(v)


def _where(loc: Iterable[Any]) -> tuple[str, str]:
    """Split a location into who ("Command 2 (trim_clip)") and the field path ("out")."""
    parts = [str(p) for p in loc if p != "body"]
    if len(parts) >= 2 and parts[0] == "commands" and parts[1].isdigit():
        n = int(parts[1]) + 1
        rest = parts[2:]
        # Pydantic puts the command type (add_clip, set_mix…) before the field; field names are camelCase.
        if rest and "_" in rest[0]:
            return f"Command {n} ({rest[0]})", ".".join(rest[1:])
        return f"Command {n}", ".".join(rest)
    return "", ".".join(parts)


def sentence(err: Mapping[str, Any]) -> str:
    """One Pydantic error, as a sentence."""
    who, field = _where(err.get("loc", ()))
    kind = err.get("type", "")
    ctx = err.get("ctx") or {}
    name = field or "it"
    msg = str(err.get("msg", "")).removeprefix("Value error, ")
    match kind:
        case "missing":
            text = f"{name} is missing"
        case "extra_forbidden":
            text = f"{name} isn't a setting it takes"
        case "greater_than_equal":
            text = f"{name} must be {_value(ctx, 'ge')} or more"
        case "greater_than":
            text = f"{name} must be more than {_value(ctx, 'gt')}"
        case "less_than_equal":
            text = f"{name} must be {_value(ctx, 'le')} or less"
        case "less_than":
            text = f"{name} must be less than {_value(ctx, 'lt')}"
        case "float_parsing" | "float_type" | "int_parsing" | "int_type":
            text = f"{name} must be a number"
        case "bool_parsing" | "bool_type":
            text = f"{name} must be true or false"
        case "string_type":
            text = f"{name} must be text"
        case "literal_error" | "enum":
            text = f"{name} must be {_value(ctx, 'expected')}"
        case "union_tag_invalid":
            text = f"there is no command called '{ctx.get('tag')}'. Use one of {ctx.get('expected_tags')}"
        case "union_tag_not_found":
            text = "each command needs a type, such as add_clip"
        case "too_short":
            text = f"{name} can't be empty" if ctx.get("min_length") == 1 else f"{name} needs at least {ctx.get('min_length')} items"
        case "too_long":
            text = f"{name} can have at most {ctx.get('max_length')} items"
        case "string_pattern_mismatch":
            text = f"{name} isn't a valid ID (letters, digits, - and _)"
        case "json_invalid":
            text = "the request isn't valid JSON"
        case _:
            text = f"{field}: {msg}" if field else msg
    text = text[:1].upper() + text[1:] if not who else text
    return f"{who}: {text}" if who else text


def plain(errors: Iterable[Mapping[str, Any]]) -> str:
    out: list[str] = []
    for e in errors:
        s = sentence(e)
        if s not in out:
            out.append(s)
    return "; ".join(out) + ("" if not out or out[-1].endswith(".") else ".")
