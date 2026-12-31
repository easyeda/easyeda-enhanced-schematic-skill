"""Shared SVG root and stable serializer for both offline previews."""
from xml.dom import XML_NAMESPACE
from xml.etree import ElementTree as ET
from urllib.parse import urljoin

# SVG requires its XML namespace. Resolving the identifier is entirely local.
SVG_NAMESPACE = urljoin(XML_NAMESPACE, "/2000/svg")


def canvas(**attrs):
    return ET.Element("svg", xmlns=SVG_NAMESPACE, **attrs)


def serialize(root):
    ET.indent(root)
    return ET.tostring(root, encoding="unicode")+"\n"
