import xml.etree.ElementTree as ET

import pytest

from common.serialization import (
    BadBody,
    NotAcceptable,
    UnsupportedMediaType,
    dumps,
    negotiate_format,
    parse_body,
)


@pytest.mark.parametrize("fmt_param,accept,expected", [
    (None, None, "json"),
    (None, "", "json"),
    (None, "*/*", "json"),
    (None, "application/xml", "xml"),
    (None, "text/xml", "xml"),
    (None, "application/json", "json"),
    (None, "application/xml;q=0.5, application/json;q=0.9", "json"),
    (None, "application/json;q=0.1, application/xml", "xml"),
    (None, "text/html, application/xml;q=0.8", "xml"),
    ("xml", "application/json", "xml"),
    ("JSON", "application/xml", "json"),
])
def test_negotiate_format(fmt_param, accept, expected):
    assert negotiate_format(fmt_param, accept) == expected


@pytest.mark.parametrize("fmt_param,accept", [
    (None, "text/html"),
    (None, "application/json;q=0"),
    ("yaml", None),
])
def test_negotiate_format_not_acceptable(fmt_param, accept):
    with pytest.raises(NotAcceptable):
        negotiate_format(fmt_param, accept)


def test_xml_page_uses_item_tag_and_nil():
    page = {"items": [{"id": 1, "email": None, "salary": 1500.0}], "total": 1}
    root = ET.fromstring(dumps(page, "xml", root="employees", item_tag="employee"))
    assert root.tag == "employees"
    employee = root.find("items/employee")
    assert employee.findtext("id") == "1"
    assert employee.find("email").get("nil") == "true"
    assert employee.findtext("salary") == "1500.0"
    assert root.findtext("total") == "1"


def test_json_round_trip():
    assert parse_body(dumps({"id": 1, "name": "Ană"}, "json"), "application/json") == {"id": 1, "name": "Ană"}


def test_parse_xml_body():
    raw = b"<update><id>3</id><changes><salary>2500</salary></changes></update>"
    assert parse_body(raw, "application/xml; charset=utf-8") == {"id": "3", "changes": {"salary": "2500"}}


def test_parse_body_errors():
    with pytest.raises(BadBody):
        parse_body(b"{not json", "application/json")
    with pytest.raises(BadBody):
        parse_body(b"<a><b></a>", "application/xml")
    with pytest.raises(BadBody):
        parse_body(b"[1, 2]", "application/json")
    with pytest.raises(BadBody):
        parse_body(b"", "application/json")
    with pytest.raises(UnsupportedMediaType):
        parse_body(b"a=1", "application/x-www-form-urlencoded")


def test_xml_rejects_external_entities():
    raw = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
           b"<employee><id>&e;</id></employee>")
    with pytest.raises(BadBody):
        parse_body(raw, "application/xml")
