"""The app contract: what the Architect agent produces and every later agent builds against.

The Architect returns an AppSpec (entities, fields, acceptance rules). The OpenAPI document and
the SQL DDL are compiled from it deterministically, so they always agree with each other.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

FieldType = Literal["string", "text", "integer", "number", "boolean", "date", "datetime"]

SQL_TYPES: dict[str, str] = {
    "string": "VARCHAR(255)",
    "text": "TEXT",
    "integer": "INTEGER",
    "number": "DOUBLE PRECISION",  # NUMERIC overflowed (12,2) and came back as Decimal strings
    "boolean": "BOOLEAN",
    "date": "DATE",
    "datetime": "TIMESTAMPTZ",
}

OPENAPI_TYPES: dict[str, dict] = {
    "string": {"type": "string", "maxLength": 255},
    "text": {"type": "string"},
    "integer": {"type": "integer", "minimum": -2147483648, "maximum": 2147483647},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "date": {"type": "string", "format": "date"},
    "datetime": {"type": "string", "format": "date-time"},
}

_IDENT = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_PASCAL = re.compile(r"^[A-Z][A-Za-z0-9]{0,39}$")
_RESERVED = {"id", "created_at", "user", "order", "group", "select", "table", "from", "where", "limit"}


class FieldSpec(BaseModel):
    name: str
    type: FieldType
    required: bool = True
    unique: bool = False
    default: bool | None = Field(default=None, strict=True, description="Explicit boolean default when omitted; null means no default")
    minimum: float | None = Field(default=None, description="Lowest allowed value for integer or number fields")
    maximum: float | None = Field(default=None, description="Highest allowed value for integer or number fields")

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if not _IDENT.match(v):
            raise ValueError(f"field name {v!r} must be snake_case, start with a letter, max 40 chars")
        if v in _RESERVED:
            raise ValueError(f"field name {v!r} is reserved")
        return v

    @model_validator(mode="after")
    def _minimum_only_for_numbers(self) -> FieldSpec:
        if self.default is not None and self.type != "boolean":
            raise ValueError("default is currently supported only for boolean fields")
        if self.minimum is not None and self.type not in ("integer", "number"):
            raise ValueError(f"field {self.name!r}: minimum is only allowed on integer or number fields")
        if self.type == "integer" and self.minimum is not None and self.minimum > 2147483647:
            raise ValueError(f"field {self.name!r}: minimum exceeds PostgreSQL INTEGER capacity")
        if self.maximum is not None and self.type not in ("integer", "number"):
            raise ValueError(f"field {self.name!r}: maximum is only allowed on integer or number fields")
        if any(v is not None and not math.isfinite(v) for v in (self.minimum, self.maximum)):
            raise ValueError(f"field {self.name!r}: bounds must be finite")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError(f"field {self.name!r}: minimum cannot exceed maximum")
        if self.type == "integer":
            low = max(-2147483648, math.ceil(self.minimum) if self.minimum is not None else -2147483648)
            high = min(2147483647, math.floor(self.maximum) if self.maximum is not None else 2147483647)
            if low > high:
                raise ValueError(f"field {self.name!r}: bounds contain no PostgreSQL INTEGER value")
        return self


class EntitySpec(BaseModel):
    name: str = Field(description="Singular PascalCase name, e.g. Item")
    plural: str = Field(description="snake_case plural used for the table and route, e.g. items")
    fields: list[FieldSpec] = Field(min_length=1, max_length=15)

    @field_validator("name")
    @classmethod
    def _valid_entity(cls, v: str) -> str:
        if not _PASCAL.match(v):
            raise ValueError(f"entity name {v!r} must be PascalCase")
        return v

    @field_validator("plural")
    @classmethod
    def _valid_plural(cls, v: str) -> str:
        if not _IDENT.match(v) or v in _RESERVED:
            raise ValueError(f"plural {v!r} must be snake_case and not reserved")
        return v

    @model_validator(mode="after")
    def _unique_fields(self) -> EntitySpec:
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError(f"entity {self.name}: duplicate field names")
        return self


class AcceptanceRule(BaseModel):
    id: str = Field(pattern=r"^AC-\d{1,3}$")
    kind: Literal["api", "ui"]
    description: str = Field(min_length=5, max_length=300)


_COLOR = re.compile(r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,30}|rgba?\([\d\s.,%]+\))$")
STYLING_WORDS = re.compile(
    r"\b(colou?rs?|colou?red|background|theme|font|css|style[ds]?|styling|navy|pink|violet|cyan|whitesmoke|"
    r"white|black|blue|red|green|gr[ae]y|layout)\b",
    re.IGNORECASE,
)


_BOUND_WORDS = re.compile(r"\b(negative|positive|non-negative|nonnegative|below zero|greater than (zero|0)|"
                          r"less than (zero|0)|at least|minimum)\b", re.IGNORECASE)


class Theme(BaseModel):
    """Colours the request asks for. Applied by the Frontend agent; never tested, because tests check behaviour."""

    background: str | None = None
    primary: str | None = None
    text: str | None = None

    @field_validator("background", "primary", "text")
    @classmethod
    def _valid_color(cls, v: str | None) -> str | None:
        if v is not None and v.strip().lower() in ("", "null", "none", "default"):
            return None
        if v is not None and not _COLOR.match(v.strip()):
            raise ValueError(f"theme colour {v!r} must be a CSS colour name, hex value or rgb(...)")
        return v.strip() if v else v


class AppSpec(BaseModel):
    app_name: str = Field(min_length=2, max_length=60)
    summary: str = Field(min_length=5, max_length=400)
    entities: list[EntitySpec] = Field(min_length=1, max_length=4)
    acceptance: list[AcceptanceRule] = Field(min_length=1, max_length=20)
    theme: Theme | None = None

    @model_validator(mode="after")
    def _unique_entities(self) -> AppSpec:
        plurals = [e.plural for e in self.entities]
        names = [e.name for e in self.entities]
        if len(set(plurals)) != len(plurals) or len(set(names)) != len(names):
            raise ValueError("entity names and plurals must be unique")
        ids = [a.id for a in self.acceptance]
        if len(set(ids)) != len(ids):
            raise ValueError("acceptance rule ids must be unique")
        # A rule about negative or positive values needs the field's "minimum", or the API never enforces it and
        # the rule's test fails against a correct app (batch 4, fsb-000003).
        # Every rule problem is reported at once: fixing one at a time, the Architect fixed AC-5, broke AC-8, then
        # broke AC-7, and ran out of attempts (batch 6, fsb-000003).
        problems = []
        for rule in self.acceptance:
            if rule.kind != "api":
                continue
            ordering = rule.description.lower()
            if re.search(r"\b(list|listing|lists|returned|returns|display|displayed)\b", ordering):
                opposite = re.search(r"oldest[- ]first|ascending|chronological order|in (?:the )?order (?:they were |of )?(?:added|created|creation|insertion)", ordering)
                reverse = re.search(r"reverse chronological|reverse creation|reverse insertion", ordering)
                if opposite and not reverse:
                    problems.append(f"acceptance rule {rule.id} contradicts list ordering: the fixed API lists newest first (id descending). Use that explicit ordering; oldest-first/custom sorting is not supported.")
            # The contract has no format types, so the API cannot enforce one and a test of it fails against a
            # correct app; repair then adds the check and breaks other rules (batch 8 rerun, fsb-000023).
            if re.search(r"\b(?:invalid|valid|malformed|wrong|bad)\s+(?:e-?mail|url|phone|phone number|format)\b"
                         r"|\b(?:e-?mail|url|phone)\s+format\b|\bformat (?:of|for) (?:the )?(?:e-?mail|url|phone)",
                         ordering):
                problems.append(f"acceptance rule {rule.id} asks for format validation (email, URL or phone), which the "
                                "fixed API does not do: any non-empty text is accepted. Drop the format part of the rule.")
            # Separate clauses so "duplicates return 409; invalid quantities return 422" is valid.
            for clause in re.split(r"[;,.]|\band\b", rule.description.lower()):
                if re.search(r"\bduplicate\b|\bduplicates\b|already exists|unique (?:constraint|violation)", clause):
                    codes = set(re.findall(r"\b[245]\d\d\b", clause))
                    if codes and codes != {"409"}:
                        problems.append(f"acceptance rule {rule.id} contradicts the fixed API: duplicate unique values return 409, not {sorted(codes)}. Separate duplicate conflicts (409) from invalid input (422).")
                    # A duplicate is only rejected for a unique field (batch 9, fsb-000001: "duplicate title returns
                    # 409" with title not unique, so the API correctly returned 201 and the release was blocked).
                    after = re.search(r"\bduplicates?\s+((?:[a-z]+\s+){0,3}[a-z]+)", clause.replace("_", " "))
                    text = after.group(1) if after and "unique" not in after.group(1).split() else ""
                    named: dict[str, bool] = {}
                    for f in (f for e in self.entities for f in e.fields):
                        if text and re.search(r"\b" + re.escape(f.name.replace("_", " ")) + r"s?\b", text):
                            named[f.name] = named.get(f.name, False) or f.unique  # same name in two entities
                    if named and not any(named.values()):
                        problems.append(f"acceptance rule {rule.id} says a duplicate {sorted(named)} is rejected, but "
                                        "that field is not unique. Mark the field \"unique\": true, or drop the rule.")
        numeric = {f.name: f for e in self.entities for f in e.fields if f.type in ("integer", "number")}
        for rule in self.acceptance:
            text = rule.description.lower()
            upper = re.search(r'(?:greater than|above|at most|maximum(?: of)?|up to)\s+(-?\d+(?:\.\d+)?)', text)
            if upper and upper.group(0).startswith(('greater than', 'above')) and not re.search(r'reject|invalid|not allowed|422', text):
                upper = None
            interval = re.search(r'(?:between|from)\s+-?\d+(?:\.\d+)?\s+(?:and|to)\s+(-?\d+(?:\.\d+)?)', text)
            match = upper or interval
            if match:
                bound = float(match.group(1))
                for name, field in numeric.items():
                    if re.search(r'\b' + re.escape(name.replace('_', ' ')) + r'\b', text.replace('_', ' ')):
                        if field.maximum is None and not (field.type == 'integer' and bound >= 2147483647):
                            problems.append(f'acceptance rule {rule.id} limits {name} above but the field has no "maximum". Encode the requested upper bound in the field; do not remove the requirement.')
        for a in self.acceptance:
            if not _BOUND_WORDS.search(a.description):
                continue
            text = a.description.lower()
            unbounded = [n for n, f in numeric.items()
                         if f.minimum is None and (n in text or n.replace("_", " ") in text)]
            if unbounded:
                problems.append(
                    f"acceptance rule {a.id} limits {unbounded} (negative/positive values) but those fields have no "
                    "\"minimum\". Set minimum (for example 0) so the API enforces the rule, or drop those fields from "
                    "the rule (a field such as profit may legitimately be negative)."
                )
        styling = [a.id for a in self.acceptance if STYLING_WORDS.search(a.description)]
        if styling:
            problems.append(
                f"acceptance rules {styling} are about colours or styling. Tests check behaviour only: put the "
                "requested colours in \"theme\" and remove those rules."
            )
        if problems:
            raise ValueError("Fix all of these:\n" + "\n".join(f"- {x}" for x in problems))
        return self


class Contract(BaseModel):
    """The frozen contract. Repairs may never change it; a new contract means a new version."""

    version: Literal["1"] = "1"
    spec: AppSpec
    openapi: dict
    ddl: str
    ui: dict = Field(description="data-testid conventions shared by the Frontend agent and the Test writer")
    sha256: str

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)


def compile_openapi(spec: AppSpec) -> dict:
    """OpenAPI 3.1 document with list, create, get, update and delete routes per entity."""
    schemas: dict[str, dict] = {}
    paths: dict[str, dict] = {}
    for ent in spec.entities:
        props = {}
        required = []
        for f in ent.fields:
            prop = dict(OPENAPI_TYPES[f.type])
            if f.required and f.type in ("string", "text"):
                prop["minLength"] = 1
                prop["pattern"] = r"\S"
            if f.minimum is not None:
                prop["minimum"] = max(-2147483648, f.minimum) if f.type == "integer" else f.minimum
            if f.maximum is not None:
                prop["maximum"] = min(2147483647, f.maximum) if f.type == "integer" else f.maximum
            if f.default is not None:
                prop["default"] = f.default
            if not f.required and f.default is None:
                prop["type"] = [prop["type"], "null"]
            props[f.name] = prop
            if f.required and f.default is None:
                required.append(f.name)
        create_schema: dict = {"type": "object", "properties": props, "additionalProperties": False}
        if required:
            create_schema["required"] = required
        schemas[f"{ent.name}Create"] = create_schema
        schemas[ent.name] = {
            "allOf": [
                {"$ref": f"#/components/schemas/{ent.name}Create"},
                {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "created_at": {"type": "string", "format": "date-time"},
                    },
                    "required": ["id", "created_at"],
                },
            ]
        }
        ref = {"$ref": f"#/components/schemas/{ent.name}"}
        ref_create = {"$ref": f"#/components/schemas/{ent.name}Create"}
        not_found = {"description": "Not found"}
        invalid = {"description": "Validation error"}
        has_unique = any(f.unique for f in ent.fields)
        conflict = {"409": {"description": "A unique field value already exists"}} if has_unique else {}
        id_param = [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}]
        paths[f"/api/{ent.plural}"] = {
            "get": {
                "operationId": f"list_{ent.plural}",
                "responses": {
                    "200": {
                        "description": f"All {ent.plural}, newest first",
                        "content": {"application/json": {"schema": {"type": "array", "items": ref}}},
                    }
                },
            },
            "post": {
                "operationId": f"create_{ent.plural}",
                "requestBody": {"required": True, "content": {"application/json": {"schema": ref_create}}},
                "responses": {
                    "201": {"description": "Created", "content": {"application/json": {"schema": ref}}},
                    "422": invalid,
                    **conflict,
                },
            },
        }
        paths[f"/api/{ent.plural}/{{id}}"] = {
            "parameters": id_param,
            "get": {
                "operationId": f"get_{ent.plural}",
                "responses": {
                    "200": {"description": "Found", "content": {"application/json": {"schema": ref}}},
                    "404": not_found,
                },
            },
            "put": {
                "operationId": f"update_{ent.plural}",
                "requestBody": {"required": True, "content": {"application/json": {"schema": ref_create}}},
                "responses": {
                    "200": {"description": "Updated", "content": {"application/json": {"schema": ref}}},
                    "404": not_found,
                    "422": invalid,
                    **conflict,
                },
            },
            "delete": {
                "operationId": f"delete_{ent.plural}",
                "responses": {"204": {"description": "Deleted"}, "404": not_found},
            },
        }
    return {
        "openapi": "3.1.0",
        "info": {"title": spec.app_name, "version": "1.0.0", "description": spec.summary},
        "paths": paths,
        "components": {"schemas": schemas},
    }


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def link_fields(spec: AppSpec) -> dict[tuple[str, str], str]:
    """Integer fields named after another entity (customer_id -> Customer) are links to that entity's table:
    {(plural, field): target plural}. A link to a missing row must return 422, which only the database can
    enforce (batch 8: company_id 999999 was saved because the table had no foreign key)."""
    names: dict[str, str] = {}
    for ent in spec.entities:
        names[_snake(ent.name)] = ent.plural
        names.setdefault(ent.plural, ent.plural)
    out: dict[tuple[str, str], str] = {}
    for ent in spec.entities:
        for f in ent.fields:
            if f.type == "integer" and f.name.endswith("_id"):
                target = names.get(f.name[:-3])
                if target and target != ent.plural:
                    out[(ent.plural, f.name)] = target
    return out


def compile_ddl(spec: AppSpec) -> str:
    """Postgres DDL. Every table gets an id primary key and a created_at timestamp."""
    statements = []
    for ent in spec.entities:
        cols = ["    id SERIAL PRIMARY KEY"]
        for f in ent.fields:
            col = f"    {f.name} {SQL_TYPES[f.type]}"
            if f.default is not None:
                col += " DEFAULT " + ("TRUE" if f.default else "FALSE")
            if f.required or f.default is not None:
                col += " NOT NULL"
            if f.unique:
                col += " UNIQUE"
            if f.required and f.type in ("string", "text"):
                col += f" CHECK (length({f.name}) >= 1)"
                col += f" CHECK ({f.name} ~ '[^[:space:]]')"
            if f.minimum is not None:
                col += f" CHECK ({f.name} >= {f.minimum:g})"
            if f.maximum is not None:
                col += f" CHECK ({f.name} <= {f.maximum!r})"
            cols.append(col)
        cols.append("    created_at TIMESTAMPTZ NOT NULL DEFAULT now()")
        statements.append(f"CREATE TABLE IF NOT EXISTS {ent.plural} (\n" + ",\n".join(cols) + "\n);")
    # After every table exists, so the order of entities does not matter. Deleting a row deletes the rows
    # that link to it, so delete keeps returning 204.
    for (plural, field), target in link_fields(spec).items():
        statements.append(f"ALTER TABLE {plural} ADD CONSTRAINT {plural}_{field}_fkey FOREIGN KEY ({field}) "
                          f"REFERENCES {target}(id) ON DELETE CASCADE;")
    return "\n\n".join(statements) + "\n"


def compile_ui(spec: AppSpec) -> dict:
    """Selectors the UI must expose. The Test writer writes browser tests against these without seeing code."""
    ui: dict = {}
    for ent in spec.entities:
        p = ent.plural
        ui[p] = {
            "section": f"{p}-section",
            "form": f"{p}-form",
            "inputs": {f.name: f"{p}-input-{f.name}" for f in ent.fields},
            "submit": f"{p}-submit",
            "list": f"{p}-list",
            "row": f"{p}-row",
            "id": f"{p}-id",
            "edit_button": f"{p}-edit",
            "delete_button": f"{p}-delete",
            "error": f"{p}-error",
            "rules": [
                "Each list row carries the row test id and shows every field value as text.",
                f"Each list row shows the record's id in its own element with data-testid {p}-id (for example the "
                "first cell), so a browser test can read it to fill a link field such as customer_id.",
                "Booleans use a checkbox input; all other fields use a text, number or date input.",
                "Clicking edit fills the form with the row values; submitting then updates instead of creating.",
                "After create, update or delete the list refreshes without a page reload.",
                "Validation errors from the API (422) are shown in the error element.",
                "Inputs carry no HTML validation attributes (required, min, max, pattern): the API validates, "
                "so invalid input reaches it and its error is shown.",
            ],
        }
    return ui


def _hash(spec: AppSpec, openapi: dict, ddl: str, ui: dict) -> str:
    data = spec.model_dump(mode="json")
    # An unset new optional bound must not change legacy contract hashes.
    for entity in data["entities"]:
        for field in entity["fields"]:
            if field.get("default") is None:
                field.pop("default", None)
            if field.get("maximum") is None:
                field.pop("maximum", None)
    payload = json.dumps(
        {"spec": data, "openapi": openapi, "ddl": ddl, "ui": ui}, sort_keys=True
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def build_contract(spec: AppSpec) -> Contract:
    openapi = compile_openapi(spec)
    ddl = compile_ddl(spec)
    ui = compile_ui(spec)
    return Contract(spec=spec, openapi=openapi, ddl=ddl, ui=ui, sha256=_hash(spec, openapi, ddl, ui))
