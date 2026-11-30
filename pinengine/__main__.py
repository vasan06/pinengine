import argparse
import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from filelock import Timeout

from . import art
from .engine import Engine
from .store import Conflict, Store


def backup(engine, destination):
    dest = Path(destination).resolve()
    root = engine.store.root
    if dest == root or dest.is_relative_to(root) or dest.exists():
        raise ValueError(
            "Choose a new backup directory outside the active data directory"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        engine.generator,
        engine.publisher,
        tempfile.TemporaryDirectory(dir=dest.parent) as temp,
    ):
        staging = Path(temp) / "snapshot"
        staging.mkdir()
        target = sqlite3.connect(staging / "studio.sqlite3")
        try:
            with engine.store.connect() as source:
                source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("The snapshot did not pass its integrity check")
        finally:
            target.close()
        shutil.copytree(
            engine.store.images,
            staging / "artwork",
            ignore=shutil.ignore_patterns("*.part"),
        )
        if dest.exists():
            raise ValueError("Backup directory already exists")
        staging.rename(dest)
    return str(dest)


def main(argv=None):
    load_dotenv(Path.cwd() / ".env")
    parser = argparse.ArgumentParser(
        prog="python -m pinengine", description="Pin Studio"
    )
    actions = parser.add_subparsers(dest="action", required=True)
    serve = actions.add_parser("serve", help="Start the approval dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    generate = actions.add_parser("generate", help="Fill today's draft quota")
    generate.add_argument("--limit", type=int, choices=range(1, 51), metavar="1–50")
    actions.add_parser("tick", help="Process due IST schedule slots")
    publish = actions.add_parser("publish", help="Process a scheduled publishing slot")
    publish.add_argument(
        "--force", action="store_true", help="Use today's remaining quota immediately"
    )
    sample = actions.add_parser("sample", help="Render original 4K sample art offline")
    sample.add_argument("path", nargs="?", default="samples/orbital-lattice-4k.png")
    sample.add_argument("--algorithm", choices=art.COMPOSITIONS, default="orbit")
    sample.add_argument("--palette", choices=art.PALETTES, default="ultraviolet")
    sample.add_argument("--seed", type=int, default=4291)
    snapshot = actions.add_parser("backup", help="Make a SQLite and artwork snapshot")
    snapshot.add_argument("destination")
    args = parser.parse_args(argv)

    try:
        if args.action == "sample":
            file = Path(args.path)
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("xb") as handle:
                art.render(
                    args.algorithm,
                    args.palette,
                    args.seed,
                    (2560, 3840),
                    "Orbital Lattice",
                ).save(handle, format="PNG", compress_level=5)
            result = {"file": str(file), "width": 2560, "height": 3840}
        else:
            engine = Engine(Store(os.getenv("PIN_DATA_DIR", "data")))
            if args.action == "serve":
                if args.host not in ("localhost", "127.0.0.1", "::1"):
                    os.environ["PIN_HOST_MODE"] = "cloud"
                from .web import create_app

                uvicorn.run(
                    create_app(engine),
                    host=args.host,
                    port=args.port,
                    proxy_headers=False,
                )
                return
            if args.action == "generate":
                result = {"generated": engine.generate(limit=args.limit)}
            elif args.action == "publish":
                result = engine.publish(force=args.force)
            elif args.action == "backup":
                result = {"snapshot": backup(engine, args.destination)}
            else:
                result = engine.tick()
    except (Conflict, Timeout, ValueError, FileExistsError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
