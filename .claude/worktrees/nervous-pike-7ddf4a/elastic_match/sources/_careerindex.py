"""Parsing helpers shared by the sources ported from careerindex (decision 23): linkedin, indeed, glassdoor,
hnhiring and ycombinator. Ported from careerindex core/jobs/adapters/linkedin/index.ts, which the other
adapters imported them from.

Years asked, seniority and tech stack are tags in Elastic Match, owned by elastic_match.tag (decision 8),
so fetchers don't put them in columns: `hints()` returns them for the post's `extra` as raw hints
(yoe_min, yoe_max, seniority_hint, tech_stack). Nothing filters on them.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, timezone

# Ordered longest-first so that "Next.js" is matched before "JS" when both appear in a description.
KNOWN_TECH: list[str] = [
    "TypeScript", "JavaScript", "Python", "Ruby", "Kotlin", "Swift",
    "Scala", "Clojure", "Elixir", "Haskell", "C++", "C#", ".NET",
    "Java", "Rust", "Go", "PHP",
    "Next.js", "Nuxt.js", "SvelteKit", "NestJS", "Fastify", "Express",
    "React", "Vue", "Angular", "Svelte", "Solid",
    "Node.js", "Django", "Flask", "FastAPI", "Rails", "Spring", "Laravel",
    "PostgreSQL", "MySQL", "SQLite", "MongoDB", "Redis", "Elasticsearch",
    "Cassandra", "DynamoDB", "CockroachDB", "ClickHouse",
    "Kubernetes", "Docker", "Terraform", "Pulumi", "Ansible",
    "AWS", "GCP", "Azure", "Cloudflare", "Vercel", "Fly.io",
    "GitHub Actions", "CI/CD", "GraphQL", "gRPC", "REST",
    "Kafka", "RabbitMQ", "NATS",
    "Prometheus", "Grafana", "Datadog",
    "PyTorch", "TensorFlow", "scikit-learn", "LangChain", "OpenAI",
    "WebSockets", "WebAssembly", "Nginx", "Linux", "Bash", "Git",
    "Tailwind", "CSS", "HTML",
]
# Internal dots are part of a name ("Node.js"), so a dot before or after one blocks a match; careerindex's
# pattern also refused a sentence-ending dot ("... and Python."), which is allowed here.
_TECH_RE = [(t, re.compile(rf"(?<![\w.]){re.escape(t)}(?!\w|\.\w)", re.I)) for t in KNOWN_TECH]


def extract_yoe(text: str) -> tuple[int | None, int | None]:
    """(yoe_min, yoe_max) from "5+ years", "5 or more years", "3-5 years", "3 to 5 years", "at least 3 years"."""
    m = re.search(r"(\d+)\+\s*years?", text, re.I) or re.search(r"(\d+)\s+or\s+more\s+years?", text, re.I)
    if m:
        return int(m.group(1)), None
    m = re.search(r"(\d+)\s*[-–to ]+\s*(\d+)\s*years?", text, re.I)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"at\s+least\s+(\d+)\s+years?", text, re.I)
    if m:
        return int(m.group(1)), None
    return None, None


def extract_seniority(title: str, raw_text: str) -> str:
    """Cheap hint from title and body keywords: intern | junior | staff | senior | mid | any.
    Conservative on purpose: 'any' when unsure. A hint only; elastic_match.tag owns the seniority tag."""
    c = f"{title} {raw_text}".lower()
    if re.search(r"\bintern(ship)?\b|\bco-?op\b", c):
        return "intern"
    if re.search(r"\bjunior\b|\bentry[\s-]level\b|\bjr\.?\b|\bnew\s+grad\b", c):
        return "junior"
    if re.search(r"\bstaff\b|\bprincipal\b|\bdistinguished\b|\bfellow\b", c):
        return "staff"
    if re.search(r"\bsenior\b|\bsr\.?\b", c):
        return "senior"
    if re.search(r"\bmid[\s-]?level\b|\bintermediate\b", c):
        return "mid"
    return "any"


def extract_tech_stack(text: str) -> list[str]:
    return [t for t, rx in _TECH_RE if rx.search(text or "")]


def hints(title: str, text: str | None, *, yoe_text: str | None = None, tech_text: str | None = None) -> dict:
    """careerindex's derived fields, for `extra`. Empty values are left out."""
    lo, hi = extract_yoe(yoe_text if yoe_text is not None else (text or ""))
    out = {"yoe_min": lo, "yoe_max": hi, "seniority_hint": extract_seniority(title, text or ""),
           "tech_stack": extract_tech_stack(tech_text if tech_text is not None else (text or title))}
    return {k: v for k, v in out.items() if v not in (None, [], "any")}


# --- relative dates ----------------------------------------------------------------------------

def _minus_months(d: datetime, n: int) -> datetime:
    y, m = divmod(d.month - 1 - n, 12)
    year, month = d.year + y, m + 1
    return d.replace(year=year, month=month, day=min(d.day, calendar.monthrange(year, month)[1]))


def ago(n: int, unit: str, now: datetime | None = None) -> str:
    """The UTC date n units before now, as YYYY-MM-DD."""
    d = now or datetime.now(timezone.utc)
    if unit == "month":
        d = _minus_months(d, n)
    elif unit == "year":
        d = _minus_months(d, 12 * n)
    else:
        d -= timedelta(**{"weeks" if unit == "week" else unit + "s": n})
    return d.date().isoformat()


def today(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).date().isoformat()


def relative_date(text: str, units: str = "second|minute|hour|day|week|month|year",
                  now: datetime | None = None) -> str | None:
    """"3 days ago" -> YYYY-MM-DD; None when the text has no "N unit(s) ago"."""
    m = re.search(rf"(\d+)\s+({units})s?\s+ago", (text or "").lower())
    return ago(int(m.group(1)), m.group(2), now) if m else None


def iso_date(v: str | None) -> str | None:
    """A datetime attribute ("2024-03-15", "2024-03-15T10:00:00Z") -> YYYY-MM-DD; None if it doesn't parse."""
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.strip().replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        try:
            return date.fromisoformat(v.strip()[:10]).isoformat()
        except ValueError:
            return None
