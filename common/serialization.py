"""JSON / XML content negotiation and (de)serialization.

The client chooses the response format either with the ``format`` query
parameter (``?format=xml``) or with the ``Accept`` header. ``format`` wins
because it is easy to use from a browser.
"""
import json
import math
import xml.etree.ElementTree as ET

JSON = "json"
XML = "xml"
CONTENT_TYPES = {
    JSON: "application/json; charset=utf-8",
    XML: "application/xml; charset=utf-8",
}
_MEDIA_TO_FORMAT = {
    "application/json": JSON,
    "text/json": JSON,
    "application/xml": XML,
    "text/xml": XML,
    "application/*": JSON,
    "*/*": JSON,
}


class NotAcceptable(Exception):
    """The client accepts none of the formats we can produce."""


class UnsupportedMediaType(Exception):
    """The request body is in a format we cannot read."""


class BadBody(Exception):
    """The request body cannot be parsed."""


def negotiate_format(format_param: str | None, accept: str | None) -> str:
    if format_param:
        fmt = format_param.strip().lower()
        if fmt in (JSON, XML):
            return fmt
        raise NotAcceptable(f"unknown format '{format_param}'")
    if not accept or not accept.strip():
        return JSON
    candidates = []
    for position, part in enumerate(accept.split(",")):
        pieces = [p.strip() for p in part.split(";")]
        media = pieces[0].lower()
        quality = 1.0
        for param in pieces[1:]:
            if param.startswith("q="):
                try:
                    quality = float(param[2:])
                except ValueError:
                    quality = 0.0
        if media in _MEDIA_TO_FORMAT and quality > 0:
            candidates.append((-quality, position, _MEDIA_TO_FORMAT[media]))
    if not candidates:
        raise NotAcceptable(f"cannot produce any of: {accept}")
    candidates.sort()
    return candidates[0][2]


def content_type(fmt: str) -> str:
    return CONTENT_TYPES[fmt]


def dumps(obj, fmt: str, root: str = "response", item_tag: str = "item") -> bytes:
    if fmt == XML:
        return to_xml(obj, root, item_tag)
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return f"{value:.1f}"
    return str(value)


def _fill(element: ET.Element, value, item_tag: str) -> None:
    if isinstance(value, dict):
        for key, child_value in value.items():
            _fill(ET.SubElement(element, str(key)), child_value, item_tag)
    elif isinstance(value, list):
        for child_value in value:
            _fill(ET.SubElement(element, item_tag), child_value, item_tag)
    elif value is None:
        element.set("nil", "true")
    else:
        element.text = _text(value)


def to_xml(obj, root: str, item_tag: str = "item") -> bytes:
    if isinstance(obj, dict) and list(obj) == [root]:
        obj = obj[root]  # {"error": {...}} -> <error>...</error>, not <error><error>
    element = ET.Element(root)
    _fill(element, obj, item_tag)
    return ET.tostring(element, encoding="utf-8", xml_declaration=True)


def _element_to_value(element: ET.Element):
    children = list(element)
    if not children:
        if element.get("nil") == "true":
            return None
        return (element.text or "").strip()
    return {child.tag: _element_to_value(child) for child in children}


def parse_body(raw: bytes, content_type_header: str | None) -> dict:
    """Parse a JSON or XML request body into a dict.

    XML leaf values arrive as strings; the domain validation coerces them.
    ElementTree does not resolve external entities and the bundled expat
    (>= 2.4.1) limits entity expansion, so the parser is safe for small bodies.
    """
    media = (content_type_header or "application/json").split(";")[0].strip().lower()
    if not raw:
        raise BadBody("empty request body")
    if media in ("application/json", "text/json"):
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise BadBody(f"invalid JSON: {exc}") from exc
    elif media in ("application/xml", "text/xml"):
        try:
            data = _element_to_value(ET.fromstring(raw))
        except ET.ParseError as exc:
            raise BadBody(f"invalid XML: {exc}") from exc
    else:
        raise UnsupportedMediaType(media)
    if not isinstance(data, dict):
        raise BadBody("the body must be an object")
    return data
