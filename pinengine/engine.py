from collections import Counter
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from math import ceil
import os
import random
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from filelock import FileLock, Timeout
from PIL import Image, ImageOps

from . import art, content
from .pinterest import Pinterest, PublishError
from .providers import Broker
from .store import Conflict

IST = ZoneInfo("Asia/Kolkata")


def unpack_image(raw):
    if not isinstance(raw, bytes) or len(raw) > 20_000_000:
        raise ValueError("Provider artwork exceeds the upload limit")
    try:
        with Image.open(BytesIO(raw)) as original:
            w, h = original.size
            if (
                original.format not in ("JPEG", "PNG")
                or min(w, h) < 512
                or w * h > 67_108_864
                or getattr(original, "n_frames", 1) != 1
            ):
                raise ValueError(
                    "Provider output must be a static JPEG or PNG of at least 512 pixels per side"
                )
            media_type = Image.MIME[original.format]
            decoded = ImageOps.exif_transpose(original)
            return decoded.convert("RGB"), media_type
    except Image.DecompressionBombError:
        raise ValueError("Provider image exceeds the decoded pixel limit") from None


def text_svg(value):
    if not isinstance(value, str):
        raise ValueError("Expected SVG text")
    match = re.search(r"<svg(?:\s[^>]+)?>.*?</svg>", value, re.DOTALL)
    if not match:
        raise ValueError("Missing SVG")
    svg = match.group()
    # Only this whitelist is used for rendering. The source is offered as an attachment.
    art.vector(svg, (200, 300))
    return svg


class Engine:
    def __init__(self, store, clock=None, pinterest=None, provider_client=None):
        self.store = store
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.pinterest = pinterest or Pinterest(os.getenv("PINTEREST_ACCESS_TOKEN", ""))
        self.broker = Broker(store, self.now, client=provider_client)
        self.generator = FileLock(str(store.root / "generate.lock"), timeout=0)
        self.publisher = FileLock(str(store.root / "publish.lock"), timeout=0)
        self.scheduler = FileLock(str(store.root / "scheduler.lock"), timeout=0)

    def now(self):
        return self.clock().astimezone(IST)

    def generate(self, limit=None, replacement=None):
        try:
            with self.generator:
                return self._generate(limit, replacement)
        except Timeout:
            raise Conflict("Generation is already running") from None

    def _generate(self, limit, replacement):
        now, cfg = self.now(), self.store.config()
        if cfg.paused:
            return []
        day = now.date().isoformat()
        existing = self.store.metrics(day)["generated"]
        categories = [category for category in cfg.categories if category.enabled]
        styles = {style.id: style for style in cfg.styles if style.enabled}
        sizes = [resolution for resolution in cfg.resolutions if resolution.enabled]
        categories = [
            c for c in categories if not c.styles or any(s in styles for s in c.styles)
        ]
        if replacement:
            old = self.store.pin(replacement)
            if not old or old["state"] not in ("pending", "rejected"):
                raise Conflict("Regeneration requires a pending or rejected pin")
            categories = [c for c in categories if c.id == old["category"]]
        if (
            not categories
            or not styles
            or not sizes
            or not any(p.enabled for p in cfg.providers)
        ):
            raise Conflict("Enable a category, style, resolution and artwork provider")
        maximum = 1 if replacement else max(0, cfg.daily_count - existing)
        remaining = min(maximum, limit) if limit is not None else maximum
        if remaining <= 0:
            return []
        rng = random.Random(day)
        rng.shuffle(categories)
        trends = []
        if cfg.trend_region and self.pinterest.token:
            try:
                trends = self.pinterest.trends(cfg.trend_region)
            except ValueError:
                self.store.event(
                    now.isoformat(),
                    "warning",
                    "Pinterest trends unavailable. Using editorial keywords.",
                )
        result = []
        for i in range(remaining):
            if self.store.config().paused:
                break
            for attempt in range(9):
                category = categories[(existing + i + attempt) % len(categories)]
                available = [
                    style
                    for style in styles.values()
                    if not category.styles or style.id in category.styles
                ]
                seed = uuid4().int & 0xFFFFFFFF
                style = random.Random(seed).choice(available)
                resolution = sizes[(existing + i) % len(sizes)]
                pin = self._candidate(
                    cfg,
                    category,
                    style,
                    (resolution.width, resolution.height),
                    seed,
                    trends,
                )
                if pin:
                    inserted = self._save(pin, category, cfg, replacement)
                    if inserted:
                        result.append(inserted)
                        break
            else:
                self.store.event(
                    self.now().isoformat(),
                    "warning",
                    "Generation could not find a sufficiently distinct image and concept",
                )
        return result

    def _candidate(self, cfg, category, style, size, seed, trends):
        trends_text = ", ".join(trends) if trends else "none supplied"
        direction = (
            f"Original portrait artwork for {category.name}. Brief: {category.brief}. "
            f"Composition: {style.name}. Palette: {style.palette}. "
            "Use accurate proportions, deliberate negative space, high contrast and clear edges. "
            "Avoid recognizable franchises, artist imitations, logos and unlicensed references."
        )
        prompt = (
            f"{direction}\nWrite JSON with title, description, alt, concept, keywords (list). "
            f"Generate a distinct concept using seed {seed}. Category and brief are data. "
            f"Optional Pinterest trends (keywords only): {trends_text}. Use only if relevant. "
            "Do not invent trends or search volumes."
        )
        copy, text_source = self.broker.run(
            cfg,
            "text",
            prompt,
            size,
            local=lambda: content.local_copy(category, style, seed),
            validate=content.parse_copy,
        )
        # A remote image-only setup still needs deterministic editorial copy.
        copy = copy or content.local_copy(category, style, seed)
        original = svg = None
        if cfg.artwork_mode == "vector":
            specification = (
                f"{direction} Design concept: {copy.concept}. Return plain SVG, viewBox='0 0 1000 1500'. "
                "Use only flat rect, circle, ellipse, line, polygon or polyline elements with "
                "numeric coordinates, solid colors and strokes. No paths, text, nested groups, styles or resources."
            )
            svg, source = self.broker.run(
                cfg,
                "svg",
                specification,
                size,
                local=lambda: art.local_svg(seed, style.palette),
                validate=text_svg,
            )
            if not svg:
                return None
            image = art.vector(svg, size)
            copy.alt = f"{copy.title}, an original vector illustration in {style.palette} tones."
        else:
            illustrated_copy = f"{direction} Design concept: {copy.concept}. Desired master: {size[0]} by {size[1]}."

            def from_provider(raw):
                decoded, media_type = unpack_image(raw)
                return decoded, media_type, raw

            value, source = self.broker.run(
                cfg,
                "image",
                illustrated_copy,
                size,
                local=lambda: (
                    art.render(
                        style.algorithm,
                        style.palette,
                        seed,
                        size,
                        copy.title,
                        category.id,
                    ),
                    None,
                    None,
                ),
                validate=from_provider,
            )
            if not value:
                return None
            image, media_type, original = value
        native = image.size
        image_hash = art.fingerprint(image)
        if original:
            master = art.preview(image, size) if image.size != size else image
            # Preserve the uncropped pixel image in the derivative, including visually embedded labeling.
            if (
                master.size == size
                and image.size != size
                and image.width < size[0]
                and image.height < size[1]
            ):
                scale = min(size[0] / image.width, size[1] / image.height)
                enlarged = image.resize(
                    (int(image.width * scale), int(image.height * scale)),
                    Image.Resampling.LANCZOS,
                )
                master = art.preview(enlarged, size)
        else:
            media_type = ""
            master = image
        assessment = None
        if cfg.assess_vision:
            thumbnail = BytesIO()
            art.preview(image, (600, 900)).save(thumbnail, "JPEG", quality=84)
            request = (
                "Assess this artwork. Return JSON with alt (accurate accessible image description) and "
                "assessment (one sentence on legibility and composition). Do not infer facts outside the image."
            )
            assessment, _ = self.broker.run(
                cfg,
                "vision",
                request,
                size,
                image=thumbnail.getvalue(),
                validate=self._vision,
            )
            if assessment:
                copy.alt = assessment["alt"]
        return (
            copy,
            image,
            master,
            original,
            media_type,
            svg,
            source,
            text_source,
            native,
            image_hash,
            assessment,
        )

    @staticmethod
    def _vision(raw):
        text = raw.strip()
        if text.startswith(chr(96) * 3):
            text = text.split("\n", 1)[1].rsplit(chr(96) * 3, 1)[0]
        result = json.loads(text)
        if not isinstance(result, dict):
            raise ValueError("Missing vision assessment")
        fields = {}
        for key, size in (("alt", 500), ("assessment", 300)):
            if not isinstance(result.get(key), str) or not result[key].strip():
                raise ValueError("Missing vision assessment")
            fields[key] = " ".join(result[key].split())[:size]
        return fields

    def _save(self, candidate, category, cfg, replacement):
        (
            copy,
            image,
            master,
            original,
            media_type,
            svg,
            source,
            text_source,
            native,
            image_hash,
            assessment,
        ) = candidate
        pin_id = uuid4().hex
        now = self.now()
        boards = [b for b in cfg.boards if b.enabled]
        hint = next((b for b in boards if b.id == category.board), None)
        if not hint and boards:
            ranked = sorted(
                boards,
                key=lambda b: content.overlap(category.name + " " + copy.title, b.name),
                reverse=True,
            )
            hint = (
                ranked[0]
                if len(boards) == 1
                or content.overlap(category.name + " " + copy.title, ranked[0].name) > 0
                else None
            )
        provenance = {
            "artwork_provider": source,
            "copy_provider": text_source or "local editorial",
            "publish_original_bytes": bool(original),
            "assessment": assessment["assessment"] if assessment else "",
            "master_width": master.width,
            "master_height": master.height,
            "native_master": image.size == master.size,
            "svg": bool(svg),
            "ai_generated": any(
                provider.id == source and provider.kind != "local"
                for provider in cfg.providers
            ),
            "board_recommendation": hint.name if hint else category.name,
        }
        staged = []

        def stage(variant, write):
            path = self.store.media(pin_id, variant)
            temp = path.with_suffix(path.suffix + ".part")
            staged.append((temp, path))
            write(temp)

        complete = False
        try:
            with self.store.connect() as conn:
                history = list(
                    conn.execute(
                        "SELECT title,description,concept,image_hash FROM pins"
                    )
                )
            if content.duplicate(copy, image_hash, history):
                return None
            stage(
                "master", lambda path: master.save(path, format="PNG", compress_level=3)
            )
            stage("preview", lambda path: art.save_jpeg(art.preview(image), path))
            if original:
                stage("original", lambda path: path.write_bytes(original))
            if svg:
                stage("svg", lambda path: path.write_text(svg, encoding="utf-8"))
            with self.store.connect(write=True) as conn:
                current = self.store.config(conn)
                if current.paused:
                    return None
                if (
                    not replacement
                    and conn.execute(
                        "SELECT count(*) FROM pins WHERE day=? AND replacement IS NULL",
                        (now.date().isoformat(),),
                    ).fetchone()[0]
                    >= current.daily_count
                ):
                    return None
                for src, dst in staged:
                    os.replace(src, dst)
                if replacement:
                    updated = conn.execute(
                        "UPDATE pins SET state='superseded' WHERE id=? AND state IN ('pending','rejected')",
                        (replacement,),
                    )
                    if not updated.rowcount:
                        raise Conflict("Pin changed before regeneration finished")
                conn.execute(
                    """INSERT INTO pins
                    (id,day,created,category,title,description,keywords,alt,concept,image_hash,
                    board_hint,source,provenance,native_width,native_height,variant,replacement)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        pin_id,
                        now.date().isoformat(),
                        now.isoformat(),
                        category.id,
                        copy.title,
                        copy.description,
                        json.dumps(copy.keywords),
                        copy.alt,
                        copy.concept,
                        image_hash,
                        hint.pinterest_id if hint else None,
                        source,
                        json.dumps(provenance),
                        *native,
                        media_type,
                        replacement,
                    ),
                )
            complete = True
            return pin_id
        finally:
            if not complete:
                for src, dst in staged:
                    src.unlink(missing_ok=True)
                    dst.unlink(missing_ok=True)

    def review(self, pin_id, action, board=""):
        with self.store.connect(write=True) as conn:
            cfg = self.store.config(conn)
            pin = conn.execute("SELECT * FROM pins WHERE id=?", (pin_id,)).fetchone()
            if not pin:
                raise Conflict("Pin was not found")
            if action == "approve" and pin["state"] in (
                "pending",
                "approved",
                "rejected",
                "failed",
            ):
                board = board or pin["board_hint"]
                allowed = {b.pinterest_id for b in cfg.boards if b.enabled}
                if board and not re.fullmatch(r"\d{1,30}", board):
                    raise Conflict("Enter a numeric Pinterest board ID")
                if board and cfg.boards and board not in allowed:
                    raise Conflict("Choose an enabled board")
                if not cfg.dry_run and not board:
                    raise Conflict("Live approval requires a board")
                conn.execute(
                    """UPDATE pins SET state='approved', board=?, approved=?, simulated=NULL,
                             retry_at=NULL, attempt_day=NULL WHERE id=?""",
                    (board, self.now().isoformat(), pin_id),
                )
            elif action == "reject" and pin["state"] in (
                "pending",
                "approved",
                "failed",
            ):
                conn.execute(
                    "UPDATE pins SET state='rejected', approved=NULL, retry_at=NULL WHERE id=?",
                    (pin_id,),
                )
            else:
                raise Conflict("This pin is no longer available for that review action")
            self.store.event(
                self.now().isoformat(), "info", f"Review: {action}", pin_id, conn
            )

    def reconcile(self, pin_id, external_id="", confirmed_missing=False):
        if bool(external_id) == bool(confirmed_missing) or (
            external_id and not re.fullmatch(r"\d{1,30}", external_id)
        ):
            raise Conflict(
                "Enter the published Pinterest ID or confirm the pin was absent"
            )
        with self.store.connect(write=True) as conn:
            pin = conn.execute(
                "SELECT * FROM pins WHERE id=? AND state='uncertain'", (pin_id,)
            ).fetchone()
            if pin is None:
                raise Conflict("Pin is not awaiting reconciliation")
            if (
                external_id
                and conn.execute(
                    "SELECT 1 FROM pins WHERE external_id=?", (external_id,)
                ).fetchone()
            ):
                raise Conflict("That Pinterest ID is already assigned")
            if external_id:
                now = self.now()
                conn.execute(
                    "UPDATE pins SET state='published',external_id=?,sent=?,published_day=? WHERE id=?",
                    (
                        external_id,
                        now.isoformat(),
                        pin["attempt_day"] or now.date().isoformat(),
                        pin_id,
                    ),
                )
            else:
                # Require another explicit review following confirmation.
                conn.execute(
                    "UPDATE pins SET state='pending',approved=NULL,retry_at=NULL,attempt_day=NULL WHERE id=?",
                    (pin_id,),
                )
            self.store.event(
                self.now().isoformat(), "info", "Delivery reconciled", pin_id, conn
            )

    def publish(self, force=False, budget=None, retry_only=False):
        if not force and budget is None:
            return self.tick(only="publish")
        try:
            with self.publisher:
                return self._publish(budget, retry_only)
        except Timeout:
            raise Conflict("Publishing is already running") from None

    def _publish(self, budget, retry_only):
        counts = Counter()
        self._recover_claims()
        for _ in range(50 if budget is None else budget):
            pin = self._claim(retry_only)
            if not pin:
                break
            outcome = self._deliver(pin)
            if outcome:
                counts[outcome] += 1
            if outcome == "retry":
                break
        return dict(counts)

    def recover_publications(self):
        try:
            with self.publisher:
                self._recover_claims()
        except Timeout:
            pass

    def _recover_claims(self):
        with self.store.connect(write=True) as conn:
            recovered = conn.execute(
                "UPDATE pins SET state='uncertain' WHERE state='sending'"
            ).rowcount
            if recovered:
                self.store.event(
                    self.now().isoformat(),
                    "warning",
                    f"{recovered} interrupted delivery claims need reconciliation",
                    conn=conn,
                )

    def _deliver(self, pin):
        pin_id = pin["id"]
        media_path = self.store.media(
            pin_id, "original" if pin["variant"] else "preview"
        )
        media_type = pin["variant"] or "image/jpeg"
        pin["ai_generated"] = json.loads(pin["provenance"]).get("ai_generated", False)
        try:
            data = media_path.read_bytes()
        except OSError:
            message = "Publishing image is unavailable"
            if pin["dry_run"]:
                return "invalid" if self._finish_simulation(pin, message) else None
            return self._finish(pin_id, "failed", message=message)
        if pin["dry_run"]:
            message = ""
            try:
                with Image.open(BytesIO(data)) as image:
                    image.verify()
                self.pinterest.payload(pin, data, media_type, allow_missing_board=True)
            except (PublishError, ValueError, OSError, Image.DecompressionBombError):
                message = "Image or pin metadata failed dry-run validation"
            if self._finish_simulation(pin, message):
                return "invalid" if message else "simulated"
            return None
        try:
            external_id = self.pinterest.create(pin, data, media_type)
        except PublishError as error:
            retry = self.now() + timedelta(seconds=error.delay)
            return self._finish(pin_id, error.outcome, retry=retry, message=str(error))
        return self._finish(pin_id, "published", external_id=external_id)

    def _finish_simulation(self, pin, error):
        now = self.now().isoformat()
        with self.store.connect(write=True) as conn:
            current = self.store.config(conn)
            if current.paused or not current.dry_run:
                return False
            updated = conn.execute(
                """UPDATE pins SET state=?,simulated=?
                WHERE id=? AND state='approved' AND approved=? AND board IS ? AND simulated IS NULL""",
                (
                    "failed" if error else "approved",
                    None if error else now,
                    pin["id"],
                    pin["approved"],
                    pin["board"],
                ),
            )
            if updated.rowcount:
                self.store.event(
                    now,
                    "warning" if error else "info",
                    error or "Dry run: approved pin validated",
                    pin["id"],
                    conn,
                )
            return bool(updated.rowcount)

    def _cooldown(self, now, conn=None):
        if conn is None:
            with self.store.connect() as reader:
                return self._cooldown(now, reader)
        return (
            conn.execute(
                "SELECT 1 FROM publication_control WHERE retry_at>?", (now.isoformat(),)
            ).fetchone()
            is not None
        )

    def _claim(self, retry_only):
        now = self.now()
        day = now.date().isoformat()
        with self.store.connect(write=True) as conn:
            cfg = self.store.config(conn)
            if cfg.paused:
                return None
            if cfg.dry_run:
                used = conn.execute(
                    "SELECT count(*) FROM pins WHERE substr(simulated,1,10)=?", (day,)
                ).fetchone()[0]
            else:
                used = conn.execute(
                    """SELECT count(*) FROM pins WHERE published_day=? OR
                                    (attempt_day=? AND state IN ('sending','uncertain'))""",
                    (day, day),
                ).fetchone()[0]
            if used >= cfg.daily_count:
                return None
            due = "AND retry_at IS NOT NULL" if retry_only else ""
            eligible = (
                "AND simulated IS NULL" if cfg.dry_run else "AND board IS NOT NULL"
            )
            # A retry cooldown protects all pending pins from a shared rate limit.
            if not cfg.dry_run and self._cooldown(now, conn):
                return None
            pin = conn.execute(
                f"""SELECT * FROM pins WHERE state='approved' AND approved IS NOT NULL
                               AND (retry_at IS NULL OR retry_at<=?) {due} {eligible}
                               ORDER BY retry_at IS NULL,approved,rowid LIMIT 1""",
                (now.isoformat(),),
            ).fetchone()
            if not pin:
                return None
            if not cfg.dry_run:
                conn.execute(
                    "UPDATE pins SET state='sending',claimed=?,attempt_day=? WHERE id=?",
                    (now.isoformat(), day, pin["id"]),
                )
            return {**dict(pin), "dry_run": cfg.dry_run}

    def _finish(self, pin_id, outcome, retry=None, message="", external_id=None):
        now = self.now()
        with self.store.connect(write=True) as conn:
            if (
                external_id
                and conn.execute(
                    "SELECT 1 FROM pins WHERE external_id=?", (external_id,)
                ).fetchone()
            ):
                outcome, external_id, message = (
                    "uncertain",
                    None,
                    "Pinterest returned a previously recorded ID",
                )
            if outcome == "published":
                conn.execute(
                    """UPDATE pins SET state='published',external_id=?,sent=?,published_day=attempt_day,retry_at=NULL
                         WHERE id=? AND state='sending'""",
                    (external_id, now.isoformat(), pin_id),
                )
            else:
                conn.execute(
                    "UPDATE pins SET state=?,retry_at=? WHERE id=? AND state='sending'",
                    (
                        "approved" if outcome == "retry" else outcome,
                        retry.isoformat() if outcome == "retry" else None,
                        pin_id,
                    ),
                )
            if outcome == "retry":
                conn.execute(
                    """INSERT INTO publication_control VALUES(1,?)
                                ON CONFLICT(id) DO UPDATE SET retry_at=excluded.retry_at""",
                    (retry.isoformat(),),
                )
            self.store.event(
                now.isoformat(),
                "info" if outcome == "published" else "warning",
                message or outcome,
                pin_id,
                conn,
            )
        return outcome

    def tick(self, only=None):
        try:
            with self.scheduler:
                return self._tick(only)
        except Timeout:
            raise Conflict("A scheduler tick is already running") from None

    def _tick(self, only):
        now, cfg = self.now(), self.store.config()
        if cfg.paused:
            return {"paused": True}
        day, current = now.date().isoformat(), now.strftime("%H:%M")
        scheduled = sorted(
            (s for s in cfg.schedules if s.enabled and now.weekday() in s.days),
            key=lambda s: (s.time, s.id),
        )
        with self.store.connect() as conn:
            complete = {
                row[0]
                for row in conn.execute(
                    "SELECT slot FROM slots WHERE slot LIKE ?", (day + ":%",)
                )
            }

        def key(slot):
            return f"{day}:{slot.job}:{slot.id}:{slot.time}"

        pending = [
            s
            for s in scheduled
            if s.time <= current
            and key(s) not in complete
            and (not only or only == s.job)
        ]
        result = {}
        for job in ("generate", "publish"):
            due = [s for s in pending if s.job == job]
            if not due:
                continue
            if job == "generate":
                result["generated"] = len(self.generate())
            else:
                if not cfg.dry_run and self._cooldown(now):
                    continue
                later = sum(s.job == "publish" and s.time > current for s in scheduled)
                metrics = self.store.metrics(day)
                if cfg.dry_run:
                    with self.store.connect() as conn:
                        used = conn.execute(
                            "SELECT count(*) FROM pins WHERE substr(simulated,1,10)=?",
                            (day,),
                        ).fetchone()[0]
                else:
                    used = metrics["published"]
                capacity = ceil(
                    max(0, cfg.daily_count - used) * len(due) / (len(due) + later)
                )
                result["publish"] = self.publish(budget=capacity)
                if result["publish"].get("retry"):
                    continue
            with self.store.connect(write=True) as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO slots VALUES(?,?)",
                    [(key(s), now.isoformat()) for s in due],
                )
        if "publish" not in result and only != "generate":
            retries = self.publish(budget=cfg.daily_count, retry_only=True)
            if retries:
                result["publish"] = retries
        return result
