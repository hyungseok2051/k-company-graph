"""Automatic OpenDART 고유번호 resolution.

OpenDART indexes everything by ``corp_code`` and publishes the whole mapping as
one zipped XML (``corpCode.xml``, ~100k companies). Requiring a customer to know
an obscure 8-digit code before they see any 공시 would make the product useless
for bulk use, so this module:

1. downloads the index once and keeps it in memory + on disk for a day,
2. normalises Korean corporate names ((주), 주식회사, ㈜, spaces, punctuation),
3. verifies every candidate against DART's own ``bizr_no`` before it is used.

A name never becomes a link on its own; only a business-number match does.
"""

from __future__ import annotations

import io
import re
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from . import config
from .http import Budget, UpstreamClient, UpstreamError
from .redact import redact

_CORP_FORMS = (
    "(주)",
    "㈜",
    "주식회사",
    "(유)",
    "유한회사",
    "(사)",
    "사단법인",
    "재단법인",
    "(재)",
    "(합)",
    "합자회사",
    "합명회사",
)
_STRIP = re.compile(r"[\s\.\,\-\_\(\)\[\]\{\}'\"·:/\\|]")

_INDEX: dict[str, object] = {"loaded_at": 0.0, "rows": []}
_INDEX_TTL = 86_400.0


@dataclass(frozen=True)
class CorpRow:
    corp_code: str
    corp_name: str
    stock_code: str


def normalize_name(value: str) -> str:
    out = (value or "").strip().lower()
    for form in _CORP_FORMS:
        out = out.replace(form, "")
    return _STRIP.sub("", out)


def index_path() -> Path:
    return config.cache_dir() / "corpcode.xml"


def parse_corp_xml(xml_bytes: bytes) -> list[CorpRow]:
    rows: list[CorpRow] = []
    root = ElementTree.fromstring(xml_bytes)
    for node in root.findall("list"):
        code = (node.findtext("corp_code") or "").strip()
        name = (node.findtext("corp_name") or "").strip()
        if code and name:
            rows.append(CorpRow(corp_code=code, corp_name=name, stock_code=(node.findtext("stock_code") or "").strip()))
    return rows


def _cached_rows() -> list[CorpRow] | None:
    rows = _INDEX["rows"]
    if isinstance(rows, list) and rows and (time.monotonic() - float(_INDEX["loaded_at"])) < _INDEX_TTL:
        return rows
    return None


async def load_index(client: UpstreamClient, key: str, *, budget: Budget | None = None) -> list[CorpRow]:
    cached = _cached_rows()
    if cached is not None:
        return cached

    raw = await client.request(
        "GET",
        f"{config.OPENDART_BASE}/corpCode.xml",
        params={"crtfc_key": key},
        budget=budget or Budget(),
    )
    payload = raw.content
    if raw.json_data is not None and not payload:
        raise UpstreamError(
            "OpenDART 고유번호 목록 응답을 해석하지 못했습니다.", status="error"
        )
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            name = next((n for n in archive.namelist() if n.lower().endswith(".xml")), None)
            if name is None:
                raise UpstreamError("OpenDART 고유번호 압축 파일에 XML이 없습니다.")
            xml_bytes = archive.read(name)
    except zipfile.BadZipFile as exc:
        raise UpstreamError("OpenDART 고유번호 압축 파일이 손상되었습니다.") from exc

    rows = parse_corp_xml(xml_bytes)
    if not rows:
        raise UpstreamError("OpenDART 고유번호 목록이 비어 있습니다.")

    _INDEX["rows"] = rows
    _INDEX["loaded_at"] = time.monotonic()
    try:
        path = index_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(xml_bytes)
    except OSError:
        pass  # the in-memory index is enough
    return rows


def candidates(rows: list[CorpRow], name: str, limit: int = 3) -> list[CorpRow]:
    target = normalize_name(name)
    if not target:
        return []
    exact = [row for row in rows if normalize_name(row.corp_name) == target]
    if exact:
        return exact[:limit]
    partial = [
        row
        for row in rows
        if target in normalize_name(row.corp_name) or normalize_name(row.corp_name) in target
    ]
    partial.sort(key=lambda row: len(row.corp_name))
    return partial[:limit]


def reset_index() -> None:
    _INDEX["rows"] = []
    _INDEX["loaded_at"] = 0.0


async def resolve_corp_code(
    *,
    client: UpstreamClient,
    key: str,
    name: str,
    biz_no: str,
    budget: Budget | None = None,
) -> CorpRow | None:
    """Return the DART row whose ``bizr_no`` equals *biz_no*, or None."""
    try:
        rows = await load_index(client, key, budget=budget)
    except UpstreamError:
        return None

    from .sources import opendart

    for row in candidates(rows, name):
        try:
            payload = await client.request(
                "GET",
                f"{config.OPENDART_BASE}/company.json",
                params={"corp_code": row.corp_code, "crtfc_key": key},
                budget=budget or Budget(),
            )
        except UpstreamError:
            continue
        data = payload.json_data or {}
        verified = opendart.parse_company(data, biz_no)
        if verified.ok:
            return CorpRow(
                corp_code=row.corp_code,
                corp_name=verified.data.get("corp_name") or row.corp_name,
                stock_code=verified.data.get("stock_code") or row.stock_code,
            )
    return None


def describe(name: str) -> str:
    return redact(name)[:80]
