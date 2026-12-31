# -*- coding: utf-8 -*-

import re
from typing import Optional

from anki.cards import Card
from anki.notes import Note
from aqt import mw

# Match HTML comments, script/style blocks, HTML tags (respecting quoted
# attributes), or Anki field replacements so we never inject `edit:` inside
# HTML attributes, scripts, styles, or comments.
_TEMPLATE_TOKEN_RE = re.compile(
    r"(?P<skip>"
    r"<!--.*?-->"
    r"|<script\b[^>]*>.*?</script>"
    r"|<style\b[^>]*>.*?</style>"
    r"|<(?:[^<>\"']|\"[^\"]*\"|'[^']*')*>"
    r")"
    r"|(?P<field>{{([^{}]+)}})",
    re.IGNORECASE | re.DOTALL,
)


def note_is_image_occlusion(note: Note) -> bool:
    model = note.model()
    if not isinstance(model, dict):
        return False
    kind = model.get("originalStockKind")
    if kind is None:
        config = model.get("config")
        if isinstance(config, dict):
            kind = config.get("originalStockKind", config.get("original_stock_kind"))
    if hasattr(kind, "name"):
        kind = kind.name
    if kind == "ORIGINAL_STOCK_KIND_IMAGE_OCCLUSION":
        return True
    try:
        return int(kind) == 6
    except (TypeError, ValueError):
        pass

    try:
        backend = getattr(mw, "backend", None)
        if backend is None:
            return False
        return backend.get_image_occlusion_fields(note.mid) is not None
    except Exception:
        return False


def field_index_by_name(note: Note, field_name: str) -> Optional[int]:
    model = note.model()
    if not isinstance(model, dict):
        return None
    for idx, field in enumerate(model.get("flds", [])):
        if field.get("name") == field_name:
            return idx
    return None


def template_name_for_card(card: Card) -> str:
    try:
        template = card.template()
        return template["name"] if template else ""
    except Exception:
        return ""


def _stable_model_exclusion(model: dict, config: dict) -> dict:
    exclusions = config.get("exclusions_v2")
    if not isinstance(exclusions, dict):
        return {}
    model_id = str(model.get("id", ""))
    entry = exclusions.get(model_id, {})
    return entry if isinstance(entry, dict) else {}


def _legacy_model_exclusion(model: dict, config: dict) -> dict:
    exclusions = config.get("exclusions")
    if not isinstance(exclusions, dict):
        return {}
    entry = exclusions.get(model.get("name", ""), {})
    return entry if isinstance(entry, dict) else {}


def note_type_disabled(model: dict, config: dict) -> bool:
    stable = _stable_model_exclusion(model, config)
    if stable:
        return bool(stable.get("disabled"))
    return bool(_legacy_model_exclusion(model, config).get("disabled"))


def template_disabled(model: dict, template: dict, config: dict) -> bool:
    stable = _stable_model_exclusion(model, config)
    if stable:
        templates = stable.get("templates", [])
        return isinstance(templates, list) and template.get("ord") in templates
    templates = _legacy_model_exclusion(model, config).get("templates", [])
    return isinstance(templates, list) and template.get("name") in templates


def field_disabled(model: dict, field: dict, config: dict) -> bool:
    stable = _stable_model_exclusion(model, config)
    if stable:
        fields = stable.get("fields", [])
        return isinstance(fields, list) and field.get("ord") in fields
    fields = _legacy_model_exclusion(model, config).get("fields", [])
    return isinstance(fields, list) and field.get("name") in fields


def field_allowed_for_card(card: Card, field_name: str, config: dict) -> bool:
    try:
        model = card.note().model()
        if not isinstance(model, dict):
            return True
        if note_type_disabled(model, config):
            return False
        field_idx = field_index_by_name(card.note(), field_name)
        if field_idx is not None and field_disabled(
            model, model["flds"][field_idx], config
        ):
            return False
        template = card.template()
        if template and template_disabled(model, template, config):
            return False
    except Exception:
        return True
    return True


def card_has_any_allowed_field(card: Card, config: dict) -> bool:
    model = card.note().model()
    if not isinstance(model, dict):
        return False
    for field in model.get("flds", []):
        if field_allowed_for_card(card, field["name"], config):
            return True
    return False


def fallback_field_index_for_card(card: Card, config: dict) -> int:
    note = card.note()
    model = note.model()
    model_fields = model.get("flds", []) if isinstance(model, dict) else []
    if not model_fields:
        return 0

    if note_is_image_occlusion(note):
        io_fields = None
        try:
            io_fields = mw.backend.get_image_occlusion_fields(note.mid)
        except Exception:
            io_fields = None

        preferred_indices = []
        if io_fields is not None:
            for attr in ("header", "back_extra", "comments"):
                idx = getattr(io_fields, attr, None)
                if idx is not None:
                    preferred_indices.append(int(idx))

        if not preferred_indices:
            for field_name in ("Header", "Back Extra", "Comments"):
                idx = field_index_by_name(note, field_name)
                if idx is not None:
                    preferred_indices.append(idx)

        skipped_indices = set()
        if io_fields is not None:
            for attr in ("occlusions", "image"):
                idx = getattr(io_fields, attr, None)
                if idx is not None:
                    skipped_indices.add(int(idx))

        for idx in preferred_indices:
            if 0 <= idx < len(model_fields):
                field_name = model_fields[idx]["name"]
                if field_allowed_for_card(card, field_name, config):
                    return idx

        for idx, field in enumerate(model_fields):
            if idx in skipped_indices:
                continue
            if field_allowed_for_card(card, field["name"], config):
                return idx

    for idx, field in enumerate(model_fields):
        if field_allowed_for_card(card, field["name"], config):
            return idx

    return 0


def add_edit_filter_to_template(template_html: str, field_names: set[str]) -> str:
    def replace(match: re.Match[str]) -> str:
        if match.group("skip") is not None:
            return match.group(0)

        inner = match.group(3).strip()
        if not inner or inner[0] in "#/^":
            return match.group(0)

        parts = [part.strip() for part in inner.split(":")]
        if not parts:
            return match.group(0)

        field_name = parts[-1]
        filters = parts[:-1]
        if field_name not in field_names:
            return match.group(0)
        # Already has edit filter -> leave as-is
        if any(filter_name.lower() == "edit" for filter_name in filters):
            return match.group(0)
        # Never wrap type-answer fields
        if any(filter_name.lower().startswith("type") for filter_name in filters):
            return match.group(0)
        # Avoid double-wrapping if somehow already prefixed
        if field_name.lower() == "edit":
            return match.group(0)

        return "{{" + ":".join(["edit", *parts]) + "}}"

    return _TEMPLATE_TOKEN_RE.sub(replace, template_html)
