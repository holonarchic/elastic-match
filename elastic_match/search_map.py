"""Search profiles: intents -> each source's own search vocabulary, plus the fetch-time include rule.

Domain-agnostic: every role word, place name and site parameter comes from a profile in
config/profiles/{name}.toml. Nothing here knows what kind of job is being searched for.

Decision 8: fetchers narrow with the site params from `plan()`, then call `include()` on each
post before storing it. Seniority is never filtered here; matched intents and the location
scope are returned so they can be stored as tags.

    from elastic_match.search_map import load
    p = load("tech-vancouver")             # or load() for config/settings.toml default_profile
    p.include("Junior Software Developer", "Vancouver, BC")   # Match(keep=True, intents=('software',), scope='vancouver', ...)
    p.plan("wellfound")                    # {"software": [...], ...}; {} if the profile maps none
    p.uses("builtin")                      # False if the profile doesn't list it or sets enabled = false
    p.source_set()                         # every source the profile runs
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config"
_PUNCT = re.compile(r"[-_/|,():]+")
_SPACE = re.compile(r"\s+")
_NONWORD = re.compile(r"[\W\d_]+")


def normalize_title(s: str) -> str:
    """Lowercase; turn - _ / | , ( ) : into spaces so titles and URL slugs match alike."""
    return _SPACE.sub(" ", _PUNCT.sub(" ", s.lower())).strip()


@dataclass(frozen=True)
class Match:
    keep: bool
    intents: tuple[str, ...]   # enabled intents the title matched (empty if the role rule failed)
    scope: str                 # scope of the first location rule that applied, or "none"
    reason: str                # "ok", "role" or "location"


@dataclass(frozen=True)
class _LocRule:
    scope: str
    keep: bool
    match: re.Pattern | None
    strip: re.Pattern | None
    remote: bool | None
    unscoped: bool


class Profile:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.name = cfg.get("name", "unnamed")
        self.intents = {k: v for k, v in cfg.get("intents", {}).items() if v.get("enabled", True)}
        self._inc = {k: [re.compile(p, re.I) for p in v.get("include", [])] for k, v in self.intents.items()}
        ex = cfg.get("exclude", {})
        self._exc = [re.compile(p, re.I) for p in ex.get("patterns", [])]
        self._override = re.compile(ex["override"], re.I) if ex.get("override") else None
        loc = cfg.get("location", {})
        self._remote = re.compile(loc["remote"], re.I) if loc.get("remote") else None
        self._default_keep = loc.get("default_keep", not loc.get("rules"))   # no rules = location-agnostic
        rx = lambda r, k: re.compile(r[k], re.I) if r.get(k) else None
        self._rules = [_LocRule(r["scope"], r["keep"], rx(r, "match"), rx(r, "strip"), r.get("remote"), r.get("unscoped", False))
                       for r in loc.get("rules", [])]

    # --- role rule -------------------------------------------------------------------
    def match_title(self, title: str) -> tuple[str, ...]:
        t = normalize_title(title)
        if any(p.search(t) for p in self._exc) and not (self._override and self._override.search(t)):
            return ()
        return tuple(k for k, pats in self._inc.items() if any(p.search(t) for p in pats))

    # --- location rule ---------------------------------------------------------------
    def _rule(self, loc: str) -> _LocRule | None:
        is_remote = bool(self._remote and self._remote.search(loc))
        for r in self._rules:
            if r.remote is not None and r.remote != is_remote:
                continue
            if r.match and not r.match.search(r.strip.sub(" ", loc) if r.strip else loc):
                continue
            if r.unscoped and _NONWORD.sub(" ", self._remote.sub(" ", loc) if self._remote else loc).strip():
                continue
            return r
        return None

    def location_scope(self, loc: str) -> str:
        r = self._rule(loc or "")
        return r.scope if r else "none"

    def location_ok(self, loc: str) -> bool:
        r = self._rule(loc or "")
        return r.keep if r else self._default_keep

    # --- the include rule ------------------------------------------------------------
    def include(self, title: str, location: str) -> Match:
        intents = self.match_title(title)
        r = self._rule(location or "")
        scope, keep_loc = (r.scope, r.keep) if r else ("none", self._default_keep)
        if not intents:
            return Match(False, (), scope, "role")
        if not keep_loc:
            return Match(False, intents, scope, "location")
        return Match(True, intents, scope, "ok")

    def prefilter_text(self, text: str) -> bool:
        """Loose rule for free-text posts: any intent pattern, plus any kept location's pattern or
        a remote word (or no location rules at all). An LLM parse follows."""
        t = normalize_title(text)
        if not any(p.search(t) for pats in self._inc.values() for p in pats):
            return False
        if not self._rules:
            return True
        return any(r.keep and r.match and r.match.search(text) for r in self._rules) or bool(
            self._remote and any(r.keep and r.remote for r in self._rules) and self._remote.search(text))

    # --- per-source vocabulary -------------------------------------------------------
    def sources(self) -> dict[str, dict]:
        return self.cfg.get("sources", {})

    def uses(self, source: str) -> bool:
        """The profile is the run's source set: a source runs when it has a [sources.NAME] table with a
        mode and `enabled` isn't false. `enabled = false` keeps the source's vocabulary but skips it."""
        s = self.sources().get(source)
        return bool(s) and s.get("enabled", True) is not False and s.get("mode") not in (None, "unprobed", "off")

    def source_set(self) -> list[str]:
        """Names of the sources this profile runs, in the order the profile lists them."""
        return [name for name in self.sources() if self.uses(name)]

    def queries(self) -> dict[str, list[str]]:
        return {k: v.get("queries", []) for k, v in self.intents.items()}

    def plan(self, source: str) -> dict[str, list]:
        """Site params per enabled intent. Unmapped intents are omitted, never guessed."""
        s = self.sources().get(source, {})
        if s.get("params_from") == "queries":
            return self.queries()
        params = s.get("params", {})
        return {k: params[k] for k in self.intents if k in params}


def profile_path(profile: str | Path | None = None) -> Path:
    if profile is None:
        with open(CONFIG / "settings.toml", "rb") as f:
            profile = tomllib.load(f)["default_profile"]
    p = Path(profile)
    return p if p.suffix == ".toml" else CONFIG / "profiles" / f"{profile}.toml"


def load(profile: str | Path | None = None) -> Profile:
    return _load(str(profile_path(profile)))


@lru_cache(maxsize=8)
def _load(path: str) -> Profile:
    with open(path, "rb") as f:
        return Profile(tomllib.load(f))
