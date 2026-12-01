"""Static configuration: feeds, namespaces, HTTP policy, topic rules."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Madrid")

# --------------------------------------------------------------------------- feeds
FEEDS: dict[str, str] = {
    "placsp": (
        "https://contrataciondelestado.es/sindicacion/sindicacion_643/"
        "licitacionesPerfilesContratanteCompleto3.atom"
    ),
    "aggregated": (
        "https://contrataciondelestado.es/sindicacion/sindicacion_1044/"
        "PlataformasAgregadasSinMenores.atom"
    ),
}

# Extra syndications that can be enabled by adding them to the crawl list.
OPTIONAL_FEEDS: dict[str, str] = {
    "menores": (
        "https://contrataciondelestado.es/sindicacion/sindicacion_1143/"
        "contratosMenoresPerfilesContratantes.atom"
    ),
}

DEFAULT_FEEDS: tuple[str, ...] = ("placsp", "aggregated")

# Substrings of an .atom/.zip filename used to infer the feed when reading local files.
FEED_FILENAME_HINTS: dict[str, str] = {
    "PlataformasAgregadas": "aggregated",
    "contratosMenores": "menores",
    "licitacionesPerfilesContratante": "placsp",
}

# --------------------------------------------------------------------------- namespaces
NAMESPACES: dict[str, str] = {
    "atom": "http://www.w3.org/2005/Atom",
    "at": "http://purl.org/atompub/tombstones/1.0",
    "cbc": "urn:dgpe:names:draft:codice:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:dgpe:names:draft:codice:schema:xsd:CommonAggregateComponents-2",
    "cac-place-ext": "urn:dgpe:names:draft:codice-place-ext:schema:xsd:CommonAggregateComponents-2",
    "cbc-place-ext": "urn:dgpe:names:draft:codice-place-ext:schema:xsd:CommonBasicComponents-2",
}
# Prefixes whose absence on a page is a hard error. `at` is only declared on pages
# that actually carry tombstones on some publishers, so its absence is a warning.
REQUIRED_NAMESPACES: tuple[str, ...] = ("atom", "cbc", "cac", "cac-place-ext", "cbc-place-ext")

# --------------------------------------------------------------------------- HTTP
USER_AGENT = (
    "placsp-scraper/0.1 (open-data research client; "
    "+https://contrataciondelestado.es/wps/portal/DatosAbiertos)"
)
TIMEOUT = 60
PAGE_DELAY = 1.0
RETRY_TOTAL = 5
RETRY_BACKOFF = 1.0
RETRY_STATUS = (429, 500, 502, 503, 504)

# --------------------------------------------------------------------------- limits & paths
DEFAULT_MAX_PAGES = 200
DEFAULT_MAX_AMOUNT = 70000.0
MAX_DOC_BYTES = 100 * 1024 * 1024
MAX_ZIP_MEMBER_BYTES = 200 * 1024 * 1024
MIN_CHARS_PER_PAGE = 200
OUTPUT_DIR = Path("output")
CACHE_DIR = Path("cache")

# --------------------------------------------------------------------------- topic rules
CPV_PREFIXES: tuple[str, ...] = ("72", "48")
CPV_REVIEW_ONLY_PREFIXES: tuple[str, ...] = ("48",)

KEYWORDS: tuple[str, ...] = (
    r"software",
    r"desarrollo web",
    r"pagina web",
    r"paginas web",
    r"sitio web",
    r"portal web",
    r"portal de transparencia",
    r"sede electronica",
    r"aplicacion (movil|web|informatica)",
    r"aplicaciones (moviles|web|informaticas)",
    r"app movil",
    r"plataforma (digital|web|tecnologica)",
    r"inteligencia artificial",
    r"\bia\b",
    r"machine learning",
    r"aprendizaje automatico",
    r"deep learning",
    r"chatbot",
    r"asistente virtual",
    r"modelo de lenguaje",
    r"llm",
    r"algoritmo",
    r"desarrollo informatico",
    r"programacion informatica",
    r"saas",
    r"cloud",
    r"nube",
    # Co-official languages (the aggregated feed publishes many entries in them).
    # Catalan
    r"programari",
    r"desenvolupament (web|de programari|informatic)",
    r"lloc web",
    r"seu electronica",
    r"aplicacio (mobil|web|informatica)",
    r"aplicacions (mobils|web|informatiques)",
    r"intel.?ligencia artificial",
    r"xatbot",
    r"assistent virtual",
    # Galician
    r"intelixencia artificial",
    r"paxina web",
    r"desenvolvemento (web|de software|informatico)",
    # Basque
    r"adimen artifiziala",
)
KEYWORD_PATTERN = re.compile(r"\b(" + "|".join(KEYWORDS) + r")\b", re.IGNORECASE)


def normalize_text(text: str | None) -> str:
    """Lowercase, strip accents (NFKD) and collapse whitespace."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())
