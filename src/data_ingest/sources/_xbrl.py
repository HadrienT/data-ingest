"""Reading a filing's own XBRL files: its facts, dimensions included, and its
calculation trees.

EDGAR's company facts API (`sec-fundamentals`) leaves out every fact with a
dimension; the filing keeps them. A filing's XBRL is one archive,
`<accession>-xbrl.zip`, with the instance (the facts) and the linkbases. Since
Inline XBRL (2019 for the largest filers) the archive holds the facts inside
the HTML report instead, and EDGAR publishes the instance it extracts from it
next to it, as `<report>_htm.xml`: a second request.

Leading underscore so the registry's auto-discovery skips this module.
"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Tuple

from ._sec_common import ARCHIVE_URL, SecClient

_XBRLI = "{http://www.xbrl.org/2003/instance}"
_XBRLDI = "{http://xbrl.org/2006/xbrldi}"
_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"

#: ((axis, member), ...) sorted, prefixes included; () for a fact without a dimension.
Dimensions = Tuple[Tuple[str, str], ...]
#: {parent: [(child, weight), ...]} of one statement or note.
Tree = Dict[str, List[Tuple[str, float]]]

#: `decimals="INF"`: an exact figure.
EXACT = 99


@dataclass(frozen=True)
class Fact:
    """A figure over a period. `decimals`: it is rounded to 10^-decimals."""

    concept: str  # "us-gaap:CostOfRevenue"
    start: date
    end: date
    dimensions: Dimensions
    value: float
    decimals: int
    unit: str

    @property
    def rounding(self) -> float:
        """The most the figure can be off by its rounding."""
        return 0.0 if self.decimals >= EXACT else 0.5 * 10.0 ** -self.decimals


@dataclass(frozen=True)
class FilingXbrl:
    facts: List[Fact]
    trees: Dict[str, Tree]


def fetch_filing(client: SecClient, cik: int, accession: str) -> Optional[FilingXbrl]:
    """The XBRL of one filing, or None when EDGAR has none for it."""
    folder = accession.replace("-", "")
    archive = client.get_bytes(ARCHIVE_URL.format(cik=cik, accession=folder, document=f"{accession}-xbrl.zip"))
    if archive is None:
        return None
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        names = files.namelist()
        pages = [n for n in names if n.lower().endswith((".htm", ".html"))]
        reports = [n for n in pages if b"ix:header" in files.read(n)]
        linkbases = [files.read(n) for n in names if n.lower().endswith((".xml", ".xsd"))]
    if reports:
        # EDGAR names the instance after the report, or after another page of
        # it when the report is in several (utx-20191231_d2.htm).
        schemas = tuple(n[:-len(".xsd")] for n in names if n.lower().endswith(".xsd"))
        others = [n for n in pages if n not in reports and n.startswith(schemas)]
        for report in reports + others:
            document = f"{report.rsplit('.', 1)[0]}_htm.xml"
            instance = client.get_bytes(ARCHIVE_URL.format(cik=cik, accession=folder, document=document))
            if instance is not None:
                break
        else:
            return None
    else:
        instance = next((x for x in linkbases if _root_tag(x) == f"{_XBRLI}xbrl"), None)
        if instance is None:
            return None
    trees: Dict[str, Tree] = {}
    for content in linkbases:
        if b"calculationLink" in content:
            for role, tree in parse_calculations(content).items():
                trees.setdefault(role, {}).update(tree)
    return FilingXbrl(parse_instance(instance), trees)


def _root_tag(content: bytes) -> str:
    for _, element in ET.iterparse(io.BytesIO(content), events=("start",)):
        return element.tag
    return ""


def parse_instance(content: bytes) -> List[Fact]:
    """The numeric facts over a period (a duration, not an instant). Of a fact
    tagged several times, the most precise is kept."""
    prefixes: Dict[str, str] = {}
    root = None
    for event, item in ET.iterparse(io.BytesIO(content), events=("start-ns", "start")):
        if event == "start-ns":
            prefixes.setdefault(item[1], item[0])
        elif root is None:
            root = item
    if root is None:
        return []

    contexts: Dict[str, Tuple[date, date, Dimensions]] = {}
    for context in root.iter(f"{_XBRLI}context"):
        period = context.find(f"{_XBRLI}period")
        start = None if period is None else period.findtext(f"{_XBRLI}startDate")
        end = None if period is None else period.findtext(f"{_XBRLI}endDate")
        if not start or not end:
            continue
        dimensions = [(m.get("dimension", "").strip(), (m.text or "").strip())
                      for m in context.iter(f"{_XBRLDI}explicitMember")]
        dimensions += [(m.get("dimension", "").strip(), "".join(m.itertext()).strip())
                       for m in context.iter(f"{_XBRLDI}typedMember")]
        contexts[context.get("id", "")] = (_day(start), _day(end), tuple(sorted(dimensions)))
    units = {u.get("id", ""): (u.findtext(f"{_XBRLI}measure") or "").strip().split(":")[-1]
             for u in root.iter(f"{_XBRLI}unit")}

    facts: Dict[tuple, Fact] = {}
    for element in root:
        context = contexts.get(element.get("contextRef", ""))
        decimals = element.get("decimals")
        if context is None or decimals is None or not (element.text or "").strip():
            continue
        namespace, _, name = element.tag[1:].partition("}")
        concept = f"{prefixes.get(namespace, namespace)}:{name}"
        fact = Fact(concept, *context, float(element.text), EXACT if decimals == "INF" else int(decimals),
                    units.get(element.get("unitRef", ""), ""))
        key = (concept, context, fact.unit)
        if key not in facts or fact.decimals > facts[key].decimals:
            facts[key] = fact
    return list(facts.values())


def _day(text: str) -> date:
    return date.fromisoformat(text.strip()[:10])


def parse_calculations(content: bytes) -> Dict[str, Tree]:
    """{role: tree} of a calculation linkbase, or of a schema that embeds one."""
    trees: Dict[str, Tree] = {}
    for link in ET.fromstring(content).iter(f"{_LINK}calculationLink"):
        concepts = {loc.get(f"{_XLINK}label"): loc.get(f"{_XLINK}href", "").partition("#")[2].replace("_", ":", 1)
                    for loc in link.iter(f"{_LINK}loc")}
        tree = trees.setdefault(link.get(f"{_XLINK}role", ""), {})
        for arc in link.iter(f"{_LINK}calculationArc"):
            if arc.get("use") == "prohibited":
                continue
            parent, child = concepts.get(arc.get(f"{_XLINK}from")), concepts.get(arc.get(f"{_XLINK}to"))
            if parent is None or child is None:
                continue
            term = (child, float(arc.get("weight", "1")))
            if term not in tree.setdefault(parent, []):
                tree[parent].append(term)
    return {role: tree for role, tree in trees.items() if tree}
