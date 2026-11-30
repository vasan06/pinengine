from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ProviderKind = Literal[
    "gemini",
    "openai",
    "anthropic",
    "stability",
    "flux",
    "huggingface",
    "together",
    "replicate",
    "openrouter",
    "custom",
    "local",
]
Capability = Literal["text", "vision", "image", "svg"]
CAPABILITIES = {
    "gemini": ("text", "vision", "image"),
    "openai": ("text", "vision", "image"),
    "anthropic": ("text", "vision", "svg"),
    "stability": ("image",),
    "flux": ("image",),
    "huggingface": ("text", "vision", "image"),
    "together": ("text", "vision", "image"),
    "replicate": ("image",),
    "openrouter": ("text", "vision", "image"),
    "custom": ("text", "vision", "image", "svg"),
    "local": ("text", "image", "svg"),
}
KEYS = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "stability": "STABILITY_API_KEY",
    "flux": "BFL_API_KEY",
    "huggingface": "HF_TOKEN",
    "together": "TOGETHER_API_KEY",
    "replicate": "REPLICATE_API_TOKEN",
    "openrouter": "OPENROUTER_API_KEY",
    "custom": "CUSTOM_API_KEY",
    "local": "",
}
ALGORITHMS = ("orbit", "terrain", "grid", "poster", "scene", "ribbon")
PALETTES = ("ultraviolet", "ember", "jade", "ice", "candy")


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Item(Record):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    name: str = Field(min_length=1, max_length=75)
    enabled: bool = True


class Style(Item):
    algorithm: Literal["orbit", "terrain", "grid", "poster", "scene", "ribbon"]
    palette: Literal["ultraviolet", "ember", "jade", "ice", "candy"]


class Resolution(Item):
    width: int = Field(ge=1800, le=8192)
    height: int = Field(ge=3840, le=8192)

    @model_validator(mode="after")
    def portrait(self):
        if self.width >= self.height:
            raise ValueError("Use a portrait master")
        return self


class Board(Item):
    pinterest_id: str = Field(pattern=r"^\d{1,30}$")


class Category(Item):
    brief: str = Field(min_length=3, max_length=350)
    styles: list[str] = Field(default_factory=list, max_length=30)
    board: str = ""


class Schedule(Item):
    job: Literal["generate", "publish"]
    time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    days: list[int] = Field(
        default_factory=lambda: list(range(7)), min_length=1, max_length=7
    )

    @field_validator("days")
    @classmethod
    def valid_days(cls, days):
        if len(set(days)) != len(days) or not all(0 <= day <= 6 for day in days):
            raise ValueError("Use distinct weekdays from 0 (Monday) through 6 (Sunday)")
        return days


class Provider(Item):
    kind: ProviderKind
    priority: int = Field(default=50, ge=0, le=999)
    models: dict[Capability, str] = Field(default_factory=dict)
    cost_microusd: dict[Capability, int] = Field(default_factory=dict)
    endpoint: str = Field(default="", max_length=300)
    key_env: str = Field(default="", pattern=r"^(|[A-Z][A-Z0-9_]{2,79})$")
    timeout: int = Field(default=45, ge=3, le=180)
    retries: int = Field(default=1, ge=0, le=3)
    image_options: dict[str, str | int | float | bool] = Field(
        default_factory=dict, max_length=15
    )

    @model_validator(mode="after")
    def validate_provider(self):
        if any(c not in CAPABILITIES[self.kind] for c in self.models):
            raise ValueError("Unsupported capability for this adapter")
        if any(not model or len(model) > 150 for model in self.models.values()):
            raise ValueError("Use a nonempty model ID of at most 150 characters")
        if any(not 0 < price <= 10_000_000 for price in self.cost_microusd.values()):
            raise ValueError(
                "Cost estimates must be positive and at most $10 per attempt"
            )
        if (
            self.key_env
            and not self.key_env.startswith("PROVIDER_")
            and self.key_env != KEYS[self.kind]
        ):
            raise ValueError(
                "Use the provider key name or a dedicated PROVIDER_ variable"
            )
        if self.endpoint:
            url = urlsplit(self.endpoint)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username
                or url.password
                or url.query
                or url.fragment
            ):
                raise ValueError(
                    "Provider endpoint must be an HTTPS URL without credentials or query"
                )
        if self.enabled and self.kind != "local":
            if not self.models or not self.models.keys() <= self.cost_microusd.keys():
                raise ValueError(
                    "Enabled remote providers need a model and cost for every configured capability"
                )
            if self.kind == "custom" and not self.endpoint:
                raise ValueError("Set an endpoint for the custom provider")
        return self


def default_styles():
    return [
        Style(id=a, name=n, algorithm=a, palette=p)
        for a, n, p in [
            ("orbit", "Orbital monochrome", "ultraviolet"),
            ("terrain", "After-dark landscape", "ember"),
            ("grid", "Precision stationery", "ice"),
            ("poster", "Editorial typography", "jade"),
            ("scene", "Illustrated worlds", "candy"),
            ("ribbon", "Chromatic sculpture", "ultraviolet"),
        ]
    ]


def default_categories():
    return [
        Category(id=a, name=n, brief=b, styles=s.split())
        for a, n, b, s in [
            (
                "abstract",
                "Abstract wallpapers",
                "Chromatic structures and nocturnal geometry",
                "orbit ribbon terrain",
            ),
            (
                "motivation",
                "Motivation",
                "Short original phrases about deliberate progress",
                "poster",
            ),
            (
                "decor",
                "Decor",
                "Prints for modern interiors and quiet corners",
                "ribbon terrain",
            ),
            (
                "planners",
                "Planners",
                "Usable weekly planning and priority grids",
                "grid",
            ),
            (
                "study",
                "Study",
                "Focus sessions and practical note layouts",
                "grid poster",
            ),
            (
                "practice",
                "Practice",
                "Habit practice logs and repetition grids",
                "grid poster",
            ),
            (
                "anime",
                "Anime-inspired",
                "Original cel-shaded night scenes and silhouettes",
                "scene terrain",
            ),
            (
                "cartoons",
                "Cartoons",
                "Playful original rounded characters and backgrounds",
                "scene",
            ),
            (
                "cinema",
                "Cinema-inspired",
                "Original wide-angle environments with cinematic lighting",
                "terrain scene",
            ),
            (
                "aesthetic",
                "Aesthetic designs",
                "After-dark colour studies and sculptural curves",
                "ribbon orbit",
            ),
        ]
    ]


def default_providers():
    return [
        Provider(
            id=k,
            name=n,
            kind=k,
            enabled=k == "local",
            key_env=KEYS[k],
            priority=999 if k == "local" else i * 10,
        )
        for i, (k, n) in enumerate(
            [
                ("gemini", "Gemini"),
                ("openai", "OpenAI"),
                ("anthropic", "Anthropic Claude"),
                ("stability", "Stability AI"),
                ("flux", "FLUX"),
                ("huggingface", "Hugging Face"),
                ("together", "Together AI"),
                ("replicate", "Replicate"),
                ("openrouter", "OpenRouter"),
                ("custom", "Custom endpoint"),
                ("local", "Local Python"),
            ],
            1,
        )
    ]


class Settings(Record):
    daily_count: int = Field(default=5, ge=0, le=50)
    paused: bool = False
    dry_run: bool = True
    paid_enabled: bool = False
    daily_budget_microusd: int = Field(default=0, ge=0, le=100_000_000)
    artwork_mode: Literal["raster", "vector"] = "raster"
    assess_vision: bool = False
    trend_region: str = Field(default="", pattern=r"^(|[A-Z]{2})$")
    categories: list[Category] = Field(
        default_factory=default_categories, max_length=60
    )
    styles: list[Style] = Field(default_factory=default_styles, max_length=60)
    resolutions: list[Resolution] = Field(
        default_factory=lambda: [
            Resolution(id="4k", name="4K portrait", width=2560, height=3840),
            Resolution(
                id="8k", name="8K portrait", width=5120, height=7680, enabled=False
            ),
        ],
        max_length=15,
    )
    boards: list[Board] = Field(default_factory=list, max_length=60)
    schedules: list[Schedule] = Field(
        default_factory=lambda: [
            Schedule(
                id="morning", name="Morning generation", time="08:00", job="generate"
            ),
            Schedule(
                id="midday", name="Midday publishing", time="12:30", job="publish"
            ),
            Schedule(
                id="evening", name="Evening publishing", time="19:30", job="publish"
            ),
        ],
        max_length=40,
    )
    providers: list[Provider] = Field(default_factory=default_providers, max_length=40)

    @model_validator(mode="after")
    def valid_references(self):
        for collection in (
            "categories",
            "styles",
            "resolutions",
            "boards",
            "schedules",
            "providers",
        ):
            entries = getattr(self, collection)
            if len({item.id for item in entries}) != len(entries):
                raise ValueError(f"{collection} must have unique IDs")
        if len({b.pinterest_id for b in self.boards}) != len(self.boards):
            raise ValueError("Pinterest board IDs must be unique")
        styles = {s.id for s in self.styles}
        boards = {b.id for b in self.boards}
        for category in self.categories:
            if not set(category.styles) <= styles or (
                category.board and category.board not in boards
            ):
                raise ValueError("Category references an unknown style or board")
        return self
