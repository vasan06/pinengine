import json
import random
import re
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher

SUBJECTS = {
    "abstract": (
        "Orbital Lattice",
        "Night Current",
        "Violet Resonance",
        "Magnetic Bloom",
        "Sculpted Wave",
        "Prism Junction",
    ),
    "motivation": (
        "Begin Again",
        "Choose One Step",
        "Make Room",
        "Work With Care",
        "Keep Showing Up",
        "Finish One Thing",
    ),
    "decor": (
        "Quiet Alcove",
        "Soft Geometry",
        "Nocturnal Relief",
        "Copper Valley",
        "Quiet Lines",
        "Studio Alcove",
    ),
    "planners": (
        "Weekly Map",
        "Priority Grid",
        "Seven Day Plan",
        "Week at a Glance",
        "Time Block Sheet",
        "Sunday Reset",
    ),
    "study": (
        "Focus Session",
        "Recall Map",
        "Exam Outline",
        "Reading Notes",
        "Review Sprint",
        "Study Blocks",
    ),
    "practice": (
        "Daily Reps",
        "Practice Record",
        "Progress Grid",
        "Habit Blocks",
        "Skill Review",
        "Session Notes",
    ),
    "anime": (
        "Moonlit Observatory",
        "Station After Dusk",
        "Lantern Ridge",
        "Night Familiar",
        "Silver Plateau",
        "Shadow Transit",
    ),
    "cartoons": (
        "Pocket Familiar",
        "Little Night Scout",
        "Marshmallow Moon",
        "Sleepy Stargazer",
        "Midnight Companion",
        "Rooftop Cat",
    ),
    "cinema": (
        "The Far Horizon",
        "Road to Dusk",
        "Final Light",
        "Moon Crossing",
        "Backlot Evening",
        "Long Take",
    ),
    "aesthetic": (
        "Liquid Ultraviolet",
        "Midnight Lilac",
        "Quiet Chromatics",
        "Electric Velvet",
        "Duotone Reverie",
        "Afterglow",
    ),
}
VARIANTS = (
    "Solstice",
    "Nocturne",
    "Mirage",
    "Blue Hour",
    "Stillwater",
    "Prelude",
    "Echo",
    "Meridian",
    "Drift",
    "Fugue",
    "Zenith",
    "Half Light",
    "Axis",
    "Trace",
    "Transit",
    "Halo",
    "Signal",
    "Refraction",
    "Undertow",
    "Afterlight",
    "Contour",
    "Vesper",
    "Parallel",
    "Interlude",
    "Eclipse",
    "Perspective",
    "Low Tide",
)
VIEWS = {
    "orbit": "layered luminous elliptical outlines and small stars",
    "terrain": "a low horizon, angular ridges and a backlit sun",
    "ribbon": "interlocking neon curves and a sparse star field",
    "poster": "large editorial lettering above tapered geometric linework",
    "grid": "ruled fields and crisp labels on a dark stationery layout",
    "scene": "a silhouetted subject, distant hills and a luminous moon",
}
USES = (
    "for a late-night mood board",
    "as a compact visual reference",
    "for a screen or personal collection",
    "for a dark-themed inspiration board",
    "for a personal creative project",
    "as a reference for a contrast study",
)


@dataclass
class Copy:
    title: str
    description: str
    keywords: list[str]
    alt: str
    concept: str

    def as_dict(self):
        return asdict(self)


def local_copy(category, style, seed):
    rng = random.Random(seed)
    subject = rng.choice(SUBJECTS.get(category.id, (category.name,)))
    edition = rng.choice(VARIANTS)
    physical = VIEWS[style.algorithm]
    interaction = rng.choice(
        (
            "diagonal emphasis",
            "off-centre framing",
            "central focus",
            "layered depth",
            "wide negative space",
            "tight visual rhythm",
            "balanced spacing",
            "small focal accents",
        )
    )
    title = f"{subject} / {edition}"[:100]
    return Copy(
        title,
        f"{subject} pairs {physical} with a {style.palette} palette. Save the {edition.lower()} edition {rng.choice(USES)}.",
        [
            category.name.lower(),
            subject.lower(),
            f"{style.palette} palette",
            style.name.lower(),
        ],
        f"{subject}, a portrait design with {physical} in {style.palette} tones on a near-black background.",
        f"{subject}, {edition}, {interaction}, {physical}, {style.palette}.",
    )


def parse_copy(text):
    if not isinstance(text, str) or len(text) > 12_000:
        raise ValueError("Invalid content response")
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    values = json.loads(text)
    if not isinstance(values, dict):
        raise ValueError("Expected content object")
    data = {}
    for field, limit in (
        ("title", 100),
        ("description", 500),
        ("alt", 500),
        ("concept", 400),
    ):
        v = values[field]
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Missing copy field")
        data[field] = " ".join(v.split())[:limit]
    kws = values["keywords"]
    if not isinstance(kws, list):
        raise ValueError("Missing keywords")
    data["keywords"] = list(
        dict.fromkeys(
            v.strip().lower()[:70] for v in kws[:12] if isinstance(v, str) and v.strip()
        )
    )
    if not data["keywords"]:
        raise ValueError("Missing keywords")
    return Copy(**data)


def words(value):
    return set(re.findall(r"\w+", value.casefold()))


def overlap(a, b):
    a, b = words(a), words(b)
    return len(a & b) / max(1, len(a | b))


def duplicate(candidate, phash, rows):
    for old in rows:
        if (int(phash, 16) ^ int(old["image_hash"], 16)).bit_count() <= 5:
            return True
        if candidate.title.casefold() == old["title"].casefold():
            return True
        if (
            SequenceMatcher(
                None,
                candidate.description.casefold(),
                old["description"].casefold(),
                autojunk=False,
            ).ratio()
            >= 0.95
            and overlap(candidate.title, old["title"]) >= 0.55
        ):
            return True
        if overlap(candidate.concept, old["concept"]) >= 0.84:
            return True
    return False
