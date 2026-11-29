"""Install the shared operator outlines and shaping rules."""

import json
from pathlib import Path

from fontTools.misc.roundTools import otRound
from fontTools.otlLib.builder import (
    buildCoverage,
    buildLigatureSubstSubtable,
    buildLookup,
)
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.svgLib.path import parse_path
from fontTools.ttLib.tables import otTables

ARTWORK = Path(__file__).resolve().parents[1] / "artwork"

# Match longest first and guard against partial punctuation runs.
GROUPS = {
    "ss01": [("->", "-<>=!", ">="), ("=>", "=<>!-", ">=")],
    "ss02": [
        ("!==", "!<>=", "=>"),
        ("===", "!=<>-", "=>"),
        ("==", "!=<>-", "=>"),
        ("!=", "!<>=", "=>"),
        ("<=", "<=", "=>"),
        (">=", ">-=", "=>"),
    ],
}


def attach_group(font, tag, rules, targets):
    """Append one switchable set and preserve existing lookups."""
    gsub = font["GSUB"].table
    assert gsub.Version == 0x10000
    cm = font.getBestCmap()
    rev = font.getReverseGlyphMap()

    def coverage(chars):
        return buildCoverage([cm[ord(ch)] for ch in chars], rev)

    lookups = gsub.LookupList.Lookup
    target = len(lookups)
    substitutions = {
        tuple(cm[ord(ch)] for ch in op): targets[op] for op, _, _ in rules
    }
    lookups.append(buildLookup([buildLigatureSubstSubtable(substitutions)]))

    def context(op, left="", right="", apply=False):
        table = otTables.ChainContextSubst()
        table.Format = 3
        table.BacktrackCoverage = [coverage(left)] if left else []
        table.InputCoverage = [coverage(ch) for ch in op]
        table.LookAheadCoverage = [coverage(right)] if right else []
        table.BacktrackGlyphCount = len(table.BacktrackCoverage)
        table.InputGlyphCount = len(op)
        table.LookAheadGlyphCount = len(table.LookAheadCoverage)
        table.SubstLookupRecord = []
        if apply:
            record = otTables.SubstLookupRecord()
            record.SequenceIndex = 0
            record.LookupListIndex = target
            table.SubstLookupRecord.append(record)
        table.SubstCount = len(table.SubstLookupRecord)
        return table

    contexts = []
    for op, left, right in rules:
        contexts.extend(
            (
                context(op, left=left),
                context(op, right=right),
                context(op, apply=True),
            )
        )
    lookups.append(buildLookup(contexts))
    gsub.LookupList.LookupCount = len(lookups)
    records = gsub.FeatureList.FeatureRecord
    assert all(rec.FeatureTag != tag for rec in records)
    pos = sum(rec.FeatureTag < tag for rec in records)
    record = otTables.FeatureRecord()
    record.FeatureTag = tag
    record.Feature = otTables.Feature()
    record.Feature.FeatureParams = None
    record.Feature.LookupListIndex = [target + 1]
    record.Feature.LookupCount = 1
    records.insert(pos, record)
    gsub.FeatureList.FeatureCount = len(records)
    for script in gsub.ScriptList.ScriptRecord:
        systems = [script.Script.DefaultLangSys]
        systems.extend(r.LangSys for r in script.Script.LangSysRecord)
        for lang in systems:
            if lang is None:
                continue
            if lang.ReqFeatureIndex != 0xFFFF and lang.ReqFeatureIndex >= pos:
                lang.ReqFeatureIndex += 1
            lang.FeatureIndex = sorted(
                [idx + (idx >= pos) for idx in lang.FeatureIndex] + [pos]
            )
            lang.FeatureCount = len(lang.FeatureIndex)


def apply(font):
    """Install two optional groups and use both in default shaping."""
    style = font["name"].getDebugName(2)
    paths = json.loads((ARTWORK / f"operators-{style}.json").read_text())
    cmap = font.getBestCmap()
    order = list(font.getGlyphOrder())
    used = set(order)
    free = (
        f"cid{i:05d}" for i in range(1, 65535) if f"cid{i:05d}" not in used
    )
    top = font["CFF "].cff.topDictIndex[0]
    strings = top.CharStrings
    ref = cmap[ord("=")]
    _, fd = strings.getItemAndSelector(ref)
    private = top.FDArray[fd].Private
    targets = {}
    for op, path in paths.items():
        width = 500 * len(op)
        drawing = RecordingPen()
        parse_path(path, drawing)
        bounds = BoundsPen(None)
        drawing.replay(bounds)
        pen = T2CharStringPen(
            width - private.nominalWidthX, None, roundTolerance=0
        )
        drawing.replay(pen)
        cs = pen.getCharString(private, top.GlobalSubrs)
        if len(op) == 1:
            name = cmap[ord(op)]
            assert [c for c, g in cmap.items() if g == name] == [ord(op)]
            assert top.FDSelect.gidArray[strings.charStrings[name]] == fd
            strings.charStringsIndex[strings.charStrings[name]] = cs
        else:
            name = next(free)
            strings.charStrings[name] = len(order)
            strings.charStringsIndex.append(cs)
            top.FDSelect.append(fd)
            order.append(name)
            targets[op] = name
        origin = font["VORG"][ref]
        font["VORG"][name] = origin
        font["hmtx"][name] = (width, otRound(bounds.bounds[0]))
        font["vmtx"][name] = (
            font["vmtx"][ref][0],
            otRound(origin - bounds.bounds[3]),
        )
    top.charset = order
    font.setGlyphOrder(order)
    for tag, rules in GROUPS.items():
        attach_group(font, tag, rules, targets)
    records = font["GSUB"].table.FeatureList.FeatureRecord
    groups = [
        idx
        for rec in records
        if rec.FeatureTag in GROUPS
        for idx in rec.Feature.LookupListIndex
    ]
    assert len(groups) == len(GROUPS)
    for script in font["GSUB"].table.ScriptList.ScriptRecord:
        langs = [script.Script.DefaultLangSys]
        langs.extend(rec.LangSys for rec in script.Script.LangSysRecord)
        for lang in filter(None, langs):
            assert any(
                records[i].FeatureTag == "calt" for i in lang.FeatureIndex
            )
    for rec in records:
        if rec.FeatureTag == "calt":
            rec.Feature.LookupListIndex.extend(groups)
            rec.Feature.LookupCount = len(rec.Feature.LookupListIndex)
