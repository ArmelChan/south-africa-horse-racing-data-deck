"""讀取 config/ 參考表及設定；計算 params_hash。"""

from __future__ import annotations

import csv
import hashlib
import tomllib
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path

from racedeck.errors import RaceDeckError
from racedeck.hashing import canonical_json

TIERS = {"HKJC_OFFICIAL", "LOCAL_OFFICIAL", "MEDIA", "MANUAL", "SYSTEM"}


@dataclass(frozen=True)
class Source:
    source_id: str
    display_name: str
    tier: str
    default_tz: str
    official_rating_system: str | None
    allowed_kinds: tuple[str, ...]
    synthetic: bool
    notes: str


@dataclass(frozen=True)
class Venue:
    venue_code: str
    host_jurisdiction: str
    display_name: str
    tz: str
    aliases: tuple[str, ...]
    synthetic: bool


@dataclass(frozen=True)
class FieldDef:
    field: str
    field_class: str
    entity_types: tuple[str, ...]
    allowed_tiers: tuple[str, ...]
    requires_rating_system: bool
    value_kind: str
    description: str


@dataclass(frozen=True)
class StatDef:
    definition_key: str
    source_id: str
    status: str
    description: str


@dataclass(frozen=True)
class Config:
    config_dir: Path
    settings: dict
    sources: dict[str, Source]
    venues: dict[str, Venue]
    venue_alias: dict[str, str]
    fields: dict[str, FieldDef]
    stat_defs: dict[str, StatDef]
    params_hash: str

    @property
    def tol_minutes(self) -> int:
        return int(self.settings["time"]["post_time_tolerance_minutes"])

    @property
    def weight_tol_kg(self) -> float:
        return float(self.settings["weights"]["tolerance_kg"])

    @property
    def max_pp(self) -> int:
        return int(self.settings["report"]["max_past_performances"])

    @property
    def home_suffix(self) -> str:
        return str(self.settings["identity"]["home_country_suffix"]).upper()

    @property
    def home_birthday(self) -> str:
        return str(self.settings["identity"]["home_birthday_mmdd"])

    def venue_code_for(self, raw: str) -> str | None:
        return self.venue_alias.get(venue_key(raw))


def venue_key(raw: str) -> str:
    s = unicodedata.normalize("NFKC", raw or "").strip().casefold()
    return " ".join(s.split())


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise RaceDeckError(f"[MISSING DATA: {path}] → 設定檔不存在")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return [{k.strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(fh)]


def _bool(s: str) -> bool:
    return s.strip().lower() in {"true", "1", "yes", "y"}


def _split(s: str, sep: str = ";") -> tuple[str, ...]:
    return tuple(x.strip() for x in s.split(sep) if x.strip())


def load_config(config_dir: Path) -> Config:
    config_dir = Path(config_dir)
    settings_path = config_dir / "settings.toml"
    if not settings_path.exists():
        raise RaceDeckError(f"[MISSING DATA: {settings_path}] → 請用 --config 指向 config 目錄")
    settings = tomllib.loads(settings_path.read_text(encoding="utf-8"))

    sources: dict[str, Source] = {}
    for r in _read_csv(config_dir / "sources.csv"):
        if r["tier"] not in TIERS:
            raise RaceDeckError(f"sources.csv：未知層級 {r['tier']!r}（來源 {r['source_id']}）")
        sources[r["source_id"]] = Source(
            source_id=r["source_id"],
            display_name=r["display_name"],
            tier=r["tier"],
            default_tz=r["default_tz"] or "UTC",
            official_rating_system=r.get("official_rating_system") or None,
            allowed_kinds=_split(r["allowed_kinds"]),
            synthetic=_bool(r.get("synthetic", "false")),
            notes=r.get("notes", ""),
        )

    venues: dict[str, Venue] = {}
    alias: dict[str, str] = {}
    for r in _read_csv(config_dir / "venues.csv"):
        v = Venue(
            venue_code=r["venue_code"],
            host_jurisdiction=r["host_jurisdiction"],
            display_name=r["display_name"],
            tz=r["tz"],
            aliases=_split(r["aliases"], "|"),
            synthetic=_bool(r.get("synthetic", "false")),
        )
        venues[v.venue_code] = v
        for name in (v.venue_code, v.display_name, *v.aliases):
            k = venue_key(name)
            if k in alias and alias[k] != v.venue_code:
                raise RaceDeckError(f"venues.csv：別名 {name!r} 同時指向 {alias[k]} 及 {v.venue_code}")
            alias[k] = v.venue_code

    fields: dict[str, FieldDef] = {}
    for r in _read_csv(config_dir / "fields.csv"):
        fields[r["field"]] = FieldDef(
            field=r["field"],
            field_class=r["field_class"],
            entity_types=_split(r["entity_types"]),
            allowed_tiers=_split(r["allowed_tiers"]),
            requires_rating_system=_bool(r["requires_rating_system"]),
            value_kind=r["value_kind"],
            description=r.get("description", ""),
        )

    stat_defs: dict[str, StatDef] = {}
    for r in _read_csv(config_dir / "stat_definitions.csv"):
        stat_defs[r["definition_key"]] = StatDef(
            definition_key=r["definition_key"],
            source_id=r.get("source_id", ""),
            status=(r.get("status") or "UNCONFIRMED").upper(),
            description=r.get("description", ""),
        )

    material = {
        "settings": settings,
        "sources": [asdict(s) for s in sorted(sources.values(), key=lambda s: s.source_id)],
        "venues": [asdict(v) for v in sorted(venues.values(), key=lambda v: v.venue_code)],
        "fields": [asdict(f) for f in sorted(fields.values(), key=lambda f: f.field)],
        "stat_defs": [asdict(s) for s in sorted(stat_defs.values(), key=lambda s: s.definition_key)],
    }
    params_hash = hashlib.sha256(canonical_json(material).encode("utf-8")).hexdigest()
    return Config(
        config_dir=config_dir,
        settings=settings,
        sources=sources,
        venues=venues,
        venue_alias=alias,
        fields=fields,
        stat_defs=stat_defs,
        params_hash=params_hash,
    )
