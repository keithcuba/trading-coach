"""Uploaded CSVs -> fills, using the engine's parsers and dedupe (no engine logic here).

Shared by POST /preview and POST /analyze. Parser choice mirrors the CLI's
--platform: 'mapped' (a ColumnMap), 'auto' (detect each file from its header) or a
registered parser's name.
"""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from coach_engine.ingest import dedupe
from coach_engine.models import Fill
from coach_engine.parsers.base import PARSERS, ColumnMap, ParseResult, detect
from coach_engine.parsers.mapped import parse_mapped
from coach_engine.timeutil import ET, tz_cluster_warning

log = logging.getLogger("worker.parsing")
MAPPED_DEFAULT_TZ = "America/New_York"  # a ColumnMap names no zone; ET is the stored zone


class BadInput(ValueError):
    """The request can't be parsed as given (HTTP 422)."""


@dataclass
class NeedsMapping(Exception):
    """No parser recognises this file: the client shows the column mapper."""
    file: str
    header: list[str]

    def response(self) -> dict:
        required = [n for n, f in ColumnMap.model_fields.items() if f.is_required()]
        optional = [n for n, f in ColumnMap.model_fields.items() if not f.is_required()]
        return {"status": "needs_mapping", "file": self.file, "header": self.header,
                "map_fields": {"required": required, "optional": optional}}


@dataclass
class Parsed:
    platform: str  # a parser name, 'mapped', or 'auto' when files differ
    default_tz: str
    source_tz: str
    fills: list[Fill]  # merged across files, deduped, sorted by time
    files: list[dict] = field(default_factory=list)  # [{"file", "platform"}] in upload order
    unreadable_rows: list[dict] = field(default_factory=list)  # [{"file", "rows"}]
    warnings: list[dict] = field(default_factory=list)  # [{"message", "file"}], cluster warning left out
    tz_warning: str | None = None


def check_tz(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise BadInput(f"unknown time zone {name!r} (use an IANA name such as America/New_York)") from None
    return name


def _header(name: str, path: Path) -> list[str]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            return [h.strip() for h in next(csv.reader(fh), [])]
    except UnicodeDecodeError:
        raise BadInput(f"{name}: not UTF-8 text") from None
    except csv.Error:
        raise BadInput(f"{name}: not a readable CSV") from None


def parse_uploads(files: list[tuple[str, Path]], platform: str, source_tz: str | None,
                  column_map: ColumnMap | None) -> Parsed:
    """Parse files (display name, path) in order and dedupe them into one history.

    Raises NeedsMapping for a file no parser recognises (platform 'auto'), BadInput
    for anything else the client must fix.
    """
    if not files:
        raise BadInput("no files uploaded")
    if source_tz is not None:
        check_tz(source_tz)
    if platform == "mapped" or column_map is not None:
        if column_map is None:
            raise BadInput("platform 'mapped' needs a column_map")
        tz = source_tz or MAPPED_DEFAULT_TZ
        chosen = [("mapped", MAPPED_DEFAULT_TZ, lambda p, cm=column_map, z=tz: parse_mapped(p, cm, z))
                  for _ in files]
    elif platform == "auto":
        chosen = []
        for name, path in files:
            try:
                found = detect(path)
            except UnicodeDecodeError:
                raise BadInput(f"{name}: not UTF-8 text") from None
            except csv.Error:
                raise BadInput(f"{name}: not a readable CSV") from None
            if found is None:
                raise NeedsMapping(file=name, header=_header(name, path))
            chosen.append((found.name, found.default_tz,
                           lambda p, f=found: f.parse(p, source_tz or f.default_tz)))
    else:
        parser = next((p for p in PARSERS if p.name == platform), None)
        if parser is None:
            known = ", ".join(["mapped", "auto", *(p.name for p in PARSERS)])
            raise BadInput(f"unknown platform {platform!r} (known: {known})")
        chosen = [(parser.name, parser.default_tz, lambda p: parser.parse(p, source_tz or parser.default_tz))
                  for _ in files]

    names = {c[0] for c in chosen}
    default_tz = chosen[0][1]
    # one value the web can store in uploads.platform: 'auto' for a mixed upload
    out = Parsed(platform=names.pop() if len(names) == 1 else "auto", default_tz=default_tz,
                 source_tz=source_tz or default_tz, fills=[],
                 files=[{"file": name, "platform": c[0]} for (name, _), c in zip(files, chosen, strict=True)])
    for (name, path), (chosen_name, _, parse) in zip(files, chosen, strict=True):
        try:
            res: ParseResult = parse(path)
        except UnicodeDecodeError:
            raise BadInput(f"{name}: not UTF-8 text") from None
        except csv.Error:
            raise BadInput(f"{name}: not a readable CSV") from None
        except ValueError as e:  # missing columns and the like
            raise BadInput(f"{name}: {e}") from None
        except Exception as e:  # noqa: BLE001 - an engine surprise is the file's problem, not a 500
            # type only: engine messages can hold rows of the file
            log.warning("parser %s failed on an upload: %s", chosen_name, type(e).__name__)
            raise BadInput(f"{name}: could not be read") from None
        # the parser's own cluster warning (engine timeutil) is shown once, on its own
        cluster = tz_cluster_warning([f.ts.astimezone(ET) for f in res.fills])
        for w in res.warnings:
            if cluster is not None and w == cluster:
                out.tz_warning = out.tz_warning or w
            else:
                out.warnings.append({"message": w, "file": name})
        if res.unreadable_rows:
            out.unreadable_rows.append({"file": name, "rows": res.unreadable_rows})
        out.fills, dropped = dedupe(out.fills, res.fills)
        if dropped:
            out.warnings.append({"message": f"{dropped} duplicate fill(s) already loaded from an earlier "
                                            "file were skipped.", "file": name})
    return out
