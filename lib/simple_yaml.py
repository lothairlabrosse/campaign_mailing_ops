"""Lecteur YAML minimal, sans dépendance (ni le poste ni le venv n'ont PyYAML).

Ne couvre QUE ce qu'écrivent `ramp/*.yaml` et `inventory/servers.*.yaml` :

- commentaires `#` (hors guillemets) et lignes vides ;
- mappings imbriqués par indentation ``clé: valeur`` ;
- séquences en bloc ``- élément`` et ``- clé: valeur`` (mapping dans la liste) ;
- séquences et mappings en ligne ``[a, b]`` et ``{day: 1, total: 200}`` ;
- scalaires : chaînes nues ou entre guillemets, entiers, flottants, booléens,
  ``null`` / ``~`` / vide.

Tout le reste (ancres, multi-lignes ``|`` / ``>``, tags, documents multiples)
lève ``ValueError`` : mieux vaut une erreur franche qu'une rampe mal lue.

Contrôle : la sortie est comparée à celle du YAML de Ruby
(``ruby -ryaml -rjson -e 'puts YAML.load_file(ARGV[0]).to_json'``).
"""

from __future__ import annotations

import re
from typing import Any

_INT = re.compile(r"[+-]?\d+$")
_FLOAT = re.compile(r"[+-]?(\d+\.\d*|\.\d+)([eE][+-]?\d+)?$")


def _strip_comment(line: str) -> str:
    """Coupe un commentaire ``#`` situé hors guillemets."""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote and line[i - 1] != "\\":
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return line[:i]
    return line


def _unescape(text: str, quote: str) -> str:
    if quote == '"':
        return (text.replace("\\n", "\n").replace("\\t", "\t")
                .replace('\\"', '"').replace("\\\\", "\\"))
    return text.replace("''", "'")


def _split_top(text: str, sep: str = ",") -> list[str]:
    """Découpe sur `sep` au niveau 0 (les virgules entre guillemets/parenthèses
    d'une liste ou d'un mapping en ligne ne comptent pas)."""
    parts, buf, depth, quote = [], "", 0, ""
    for i, ch in enumerate(text):
        if quote:
            buf += ch
            if ch == quote and text[i - 1] != "\\":
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append(buf)
            buf = ""
        else:
            buf += ch
    parts.append(buf)
    return [p.strip() for p in parts if p.strip()]


def _split_key(text: str) -> tuple[str, str]:
    """``clé: valeur`` → (clé, valeur) ; ``clé:`` → (clé, '')."""
    quote = ""
    for i, ch in enumerate(text):
        if quote:
            if ch == quote and text[i - 1] != "\\":
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            key = text[:i].strip()
            if len(key) >= 2 and key[0] == key[-1] and key[0] in "\"'":
                key = _unescape(key[1:-1], key[0])
            return key, text[i + 1:].strip()
    raise ValueError(f"ligne sans clé : {text!r}")


def _scalar(text: str) -> Any:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return _unescape(text[1:-1], text[0])
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(p) for p in _split_top(text[1:-1])]
    if text.startswith("{") and text.endswith("}"):
        out: dict[str, Any] = {}
        for part in _split_top(text[1:-1]):
            key, value = _split_key(part)
            out[key] = _scalar(value)
        return out
    low = text.lower()
    if low in ("", "null", "~"):
        return None
    if low in ("true", "false"):
        return low == "true"
    if _INT.match(text):
        return int(text)
    if _FLOAT.match(text):
        return float(text)
    if text[0] in "|>":
        raise ValueError("chaîne multi-lignes non gérée")
    return text


Line = tuple[int, str]          # (indentation, texte sans commentaire)


def _is_seq(line: str) -> bool:
    return line == "-" or line.startswith("- ")


def _parse_map(lines: list[Line], i: int, indent: int) -> tuple[dict, int]:
    out: dict[str, Any] = {}
    while i < len(lines) and lines[i][0] == indent and not _is_seq(lines[i][1]):
        key, rest = _split_key(lines[i][1])
        i += 1
        if rest == "":
            if i < len(lines) and lines[i][0] > indent:
                out[key], i = _parse_block(lines, i, lines[i][0])
            else:
                out[key] = None
        else:
            out[key] = _scalar(rest)
    return out, i


def _parse_seq(lines: list[Line], i: int, indent: int) -> tuple[list, int]:
    out: list[Any] = []
    while i < len(lines) and lines[i][0] == indent and _is_seq(lines[i][1]):
        rest = lines[i][1][1:].strip()
        i += 1
        if rest == "":
            if i < len(lines) and lines[i][0] > indent:
                value, i = _parse_block(lines, i, lines[i][0])
            else:
                value = None
            out.append(value)
            continue
        if rest[0] in "[{":                      # « - {day: 1, ...} »
            out.append(_scalar(rest))
            continue
        try:
            _split_key(rest)                      # « - clé: valeur »
        except ValueError:
            out.append(_scalar(rest))             # « - valeur »
            continue
        sub: list[Line] = [(indent + 2, rest)]
        while i < len(lines) and lines[i][0] > indent:
            sub.append(lines[i])
            i += 1
        value, j = _parse_map(sub, 0, indent + 2)
        if j != len(sub):
            raise ValueError(f"séquence mal indentée près de {rest!r}")
        out.append(value)
    return out, i


def _parse_block(lines: list[Line], i: int, indent: int) -> tuple[Any, int]:
    if _is_seq(lines[i][1]):
        return _parse_seq(lines, i, indent)
    return _parse_map(lines, i, indent)


def loads(text: str) -> Any:
    """Analyse un document YAML du sous-ensemble décrit en tête de module."""
    lines: list[Line] = []
    for raw in text.splitlines():
        line = _strip_comment(raw).rstrip()
        if line.strip():
            lines.append((len(line) - len(line.lstrip(" ")), line.strip()))
    if not lines:
        return {}
    value, i = _parse_block(lines, 0, lines[0][0])
    if i != len(lines):
        raise ValueError(f"indentation inattendue ligne {i + 1} : {lines[i][1]!r}")
    return value


def load(path) -> Any:
    """``loads`` depuis un fichier (UTF-8)."""
    from pathlib import Path

    return loads(Path(path).read_text(encoding="utf-8"))
