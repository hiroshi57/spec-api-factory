"""② 設計書からコードを決まった形で生成する。"""
from __future__ import annotations

import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .model import INT_MAX, INT_MIN, ROOT, Column, Domain, Spec, describe, output_fields, resolve
from .sqlbuild import build_sql, command_sql, schema_sql

OUT_PY = {"int": "int", "decimal": "str", "text": "str", "date": "datetime.date", "bool": "bool"}

env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    undefined=StrictUndefined,
    keep_trailing_newline=True,
)
env.filters["pyrepr"] = repr


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def compute_path(spec: Spec, name: str) -> Path:
    return ROOT / "app" / "compute" / f"{snake(spec.name)}__{name}.py"


def compute_fn(spec: Spec, name: str) -> str:
    return f"{snake(spec.name)}__{name}"


def value_type(c: Column, enum_ok: bool = True) -> str:
    """入力の型（範囲・桁数・長さの検査つき）。"""
    if c.type == "int":
        lo = INT_MIN if c.min is None else max(INT_MIN, int(c.min))
        hi = INT_MAX if c.max is None else min(INT_MAX, int(c.max))
        return f"Annotated[int, Strict(), Field(ge={lo}, le={hi})]"
    if c.type == "decimal":
        extra = "".join(f", {k}=decimal.Decimal({str(v)!r})" for k, v in (("ge", c.min), ("le", c.max)) if v is not None)
        return f"Annotated[decimal.Decimal, Field(max_digits={c.precision}, decimal_places={c.scale}, allow_inf_nan=False{extra})]"
    if c.type == "text":
        if c.enum and enum_ok:
            return "Literal[" + ", ".join(repr(v) for v in c.enum) + "]"
        # NUL 文字は Postgres の text に入らないので入口で断る
        return f"Annotated[str, Strict(), Field(max_length={c.max_length or 1000}, pattern=r'^[^\\x00]*$')]"
    if c.type == "date":
        return "datetime.date"
    return "Annotated[bool, Strict()]"


def _param_ctx(spec: Spec, domain: Domain) -> list[dict]:
    out = []
    for name, p in spec.params.items():
        f = resolve(spec, domain, p.column)
        assert f
        base = value_type(f.col)
        desc = p.description or f.col.description
        d = f", description={desc!r}" if desc else ""
        nullable = f.col.nullable and spec.is_command
        if p.filter == "in":
            ann = f"list[{base}]"
            if p.required:
                out.append({"name": name, "annotation": ann, "default": f" = Field(min_length=1, max_length={p.max_items}{d})"})
            else:
                out.append({"name": name, "annotation": f"Optional[{ann}]",
                            "default": f" = Field(default=None, min_length=1, max_length={p.max_items}{d})"})
        elif p.required:
            ann = f"Optional[{base}]" if nullable else base
            out.append({"name": name, "annotation": ann, "default": f" = Field({d[2:]})" if d else ""})
        elif spec.kind == "update" and not f.col.nullable:
            # 省略＝そのまま。明示の null は NOT NULL の列には入れられないので 422（既定値は検査されない）
            out.append({"name": name, "annotation": base, "default": f" = Field(default=None{d})"})
        else:
            out.append({"name": name, "annotation": f"Optional[{base}]", "default": f" = Field(default=None{d})"})
    return out


def render_api(spec: Spec, domain: Domain) -> str:
    of = output_fields(spec, domain)
    item_fields = []
    for f, c in of.items():
        ann = f"Optional[{OUT_PY[c.type]}]" if c.nullable else OUT_PY[c.type]
        desc = describe(spec, domain, f)
        item_fields.append((f, ann + (f" = Field(description={desc!r})" if desc else "")))
    rel = Path(spec.path).resolve().relative_to(ROOT).as_posix() if spec.path else spec.name
    ctx = dict(
        spec=spec,
        spec_path=rel,
        tag=Path(rel).parent.name,
        params=_param_ctx(spec, domain),
        out_fields=of,
        item_fields=item_fields,
        computes=[(n, compute_fn(spec, n), c.args) for n, c in spec.computes.items()],
    )
    if spec.is_command:
        t = domain.tables[spec.source]
        sqls = command_sql(spec, domain)
        ref_checks = [(n, f"SQL_REF_{n.upper()}") for n in spec.params if f"SQL_REF_{n.upper()}" in sqls]
        in_use = [(k, k.removeprefix("SQL_IN_USE_").lower()) for k in sqls if k.startswith("SQL_IN_USE_")]
        settable = [n for n, p in spec.params.items() if p.column not in t.primary_key and p.column != spec.lock]
        lock_param = next((n for n, p in spec.params.items() if p.column == spec.lock), None)
        return env.get_template("command.py.j2").render(
            **ctx, sqls=sqls, ref_checks=ref_checks, in_use=in_use, settable=settable, lock_param=lock_param,
        )
    return env.get_template("api.py.j2").render(**ctx, sql=build_sql(spec, domain))


def render_registry(specs: list[Spec]) -> str:
    lines = ["# 自動生成ファイル。手で直さないでください。", "from importlib import import_module", "", "MODULES = ["]
    lines += [f'    "app.generated.{snake(s.name)}",' for s in sorted(specs, key=lambda s: s.name)]
    lines += ["]", "", "", "def routers():", "    return [import_module(m).router for m in MODULES]", ""]
    return "\n".join(lines)


def outputs(specs: list[Spec], domain: Domain) -> dict[Path, str]:
    """生成するファイルの一覧（パス→中身）。"""
    files: dict[Path, str] = {ROOT / "db" / "schema.sql": schema_sql(domain, specs)}
    gen = ROOT / "app" / "generated"
    files[gen / "__init__.py"] = render_registry(specs)
    from .catalog import catalog

    files[ROOT / "docs" / "api-catalog.md"] = catalog(specs, domain)
    for s in specs:
        files[gen / f"{snake(s.name)}.py"] = render_api(s, domain)
    return files


def write(specs: list[Spec], domain: Domain) -> tuple[list[Path], list[Path]]:
    """書き出す。戻り値: (変わったファイル, 消したファイル)。"""
    files = outputs(specs, domain)
    changed = []
    for p, content in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists() or p.read_text(encoding="utf-8") != content:
            p.write_text(content, encoding="utf-8")
            changed.append(p)
    removed = []
    for p in (ROOT / "app" / "generated").glob("*.py"):
        if p not in files:
            p.unlink()
            removed.append(p)
    return changed, removed


def stale(specs: list[Spec], domain: Domain) -> list[Path]:
    """生成物が設計書と食い違っているファイル（手で直された・再生成忘れ）。"""
    files = outputs(specs, domain)
    bad = [p for p, c in files.items() if not p.exists() or p.read_text(encoding="utf-8") != c]
    bad += [p for p in (ROOT / "app" / "generated").glob("*.py") if p not in files]
    return bad
