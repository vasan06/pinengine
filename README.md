# Pin Studio

Pin Studio generates Pinterest drafts, keeps an editorial approval queue, and publishes approved pins through the Pinterest API v5. Python 3.11+, Pillow, NumPy, FastAPI and SQLite run the studio. A fresh database uses the local renderer, five drafts per IST day and dry-run publishing.

## Start locally

From the project directory in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m pinengine serve
```

Open [the local dashboard](http://127.0.0.1:8000). Generate a batch from Overview and open Pending approval to inspect the previews. Approve an individual draft, then run a publishing dry run from Overview. The approved draft and its simulation timestamp remain available for later use.

Use Categories, Schedules, Providers and Settings to manage the queue and production options. Settings links to the board, style and resolution editors. Category entries may reference style IDs and an optional preferred board. For a live approval, select or supply a valid board ID. With multiple boards configured, the studio suggests a category's preferred enabled board first, then looks for a matching board name. You decide the final board at approval.

Logs and recent jobs show operational results. Analytics shows local activity counts and can request recent Pinterest metrics for a published pin with the appropriate token.

| Default | Value |
| --- | --- |
| Time zone | Asia/Kolkata (IST, UTC+05:30) |
| Daily generation and publishing limits | Five each, configurable from 0 through 50 |
| Generation | 08:00 IST |
| Publishing | 12:30 and 19:30 IST |
| Native local master | 2560 × 3840 portrait PNG |
| Optional local master | 5120 × 7680 portrait PNG |
| Review and local pin export | 1000 × 1500 portrait JPEG |
| Remote inference | Disabled, with a daily budget of zero |
| Publishing | Dry run |

Use the CLI for maintenance and testing. These commands honor the same persisted settings and approvals as the dashboard.

```powershell
.\.venv\Scripts\python.exe -m pinengine generate --limit 1
.\.venv\Scripts\python.exe -m pinengine tick
.\.venv\Scripts\python.exe -m pinengine publish --force
.\.venv\Scripts\python.exe -m pinengine sample samples/my-artwork.png
.\.venv\Scripts\python.exe -m pytest -q
```

**Sample artwork** — [Orbital Lattice, 2560 × 3840](samples/orbital-lattice-4k.png), produced offline by the local renderer. Six raster composition families cover orbital geometry, terrain, ribbons, stationery grids, typography and illustrated scenes. The engine varies geometry, framing and subjects within those families. Vector mode supports a restricted, resource-free SVG subset with a rasterized master. Review every draft for suitability, accessibility, accuracy and usage rights before approval.

The local copy generator uses category, style, subject and variation to supply draft copy. It compares title, description, concept and visual fingerprints against previous drafts. Optional Pinterest Trends contributes actual keyword names when authorized. Editorial suggestions and model copy carry no search volume estimates. Pinterest Analytics requests recent completed days on demand. [Pinterest Trends](https://developers.pinterest.com/docs/analytics-and-reports/trends/) · [Pinterest organic analytics](https://developers.pinterest.com/docs/analytics-and-reports/organic-reporting/)

## Providers and spending

Set secret values in the local ignored .env file or inject them as environment variables through the deployment host's secret manager. The Providers editor stores environment variable **names** and configuration only. To rotate or remove a key, update the host secret and restart the service. Only the GitHub job token belongs in GitHub Secrets for this deployment.

| Adapter | Capabilities | Default key environment variable |
| --- | --- | --- |
| Gemini | Text, vision, image | GEMINI_API_KEY |
| OpenAI | Text, vision, image | OPENAI_API_KEY |
| Anthropic Claude | Text, vision, SVG | ANTHROPIC_API_KEY |
| Stability AI | Image | STABILITY_API_KEY |
| FLUX (Black Forest Labs) | Image | BFL_API_KEY |
| Hugging Face | Text, vision, image | HF_TOKEN |
| Together AI | Text, vision, image | TOGETHER_API_KEY |
| Replicate | Image | REPLICATE_API_TOKEN |
| OpenRouter | Text, vision, image | OPENROUTER_API_KEY |
| Custom endpoint | Text, vision, image, SVG | CUSTOM_API_KEY |
| Local Python | Text, raster, SVG | None |

1. In Providers, select an adapter and assign current, account-accessible model IDs, such as a text model in {"text":"MODEL_ID"} or an image model in {"image":"MODEL_ID"}. A single adapter entry can configure several capabilities using separate model IDs.
2. Set the expected worst-case cost per attempt for every configured capability, in micro-USD. For example, {"image":50000} reserves $0.05 per attempt. Keep the local adapter enabled with a larger priority number for fallback. For Claude vision assessment, enable the vision setting. For SVG design, select vector artwork mode and configure the svg capability.
3. Enter model-specific scalar image options where needed. Published output requirements depend on the provider and model. Check supported sizes, ratios, response formats and pricing before enabling paid calls. If a provider returns below the requested resolution, the studio records native dimensions, renders a comparison master and preserves the original upload bytes separately. The dashboard derivative can differ from those bytes.
4. In Settings, deliberately enable paid inference and set a daily budget. A transactional reservation counts every attempted call, including retries and ambiguous failures. Reservations use your configured estimates rather than invoice reconciliation. Use the provider's account limits to enforce a billing ceiling independently.

For custom hosts and endpoint overrides, set PIN_ALLOWED_PROVIDER_ENDPOINTS to a comma-separated list of exact trusted HTTPS endpoints, then enter the corresponding URL in Providers. For most named adapters use the API base, including the version path where applicable. The Hugging Face image override and custom adapter use the entire endpoint. The custom adapter POSTs capability, model, prompt, width, height, nullable image_base64 and options. Return {"text":"..."} for text, vision and SVG or {"image_base64":"..."} for raster. For text, the returned string is the generated copy JSON. For vision it is JSON with alt and assessment. For SVG it is the SVG markup. A non-billable metadata health probe is available for adapters that expose a compatible models route.

The studio adds no watermark. It keeps remote source raster bytes for publishing and retains provider attribution in its record. Transformed preview or master files may lose embedded or signed metadata. Use the preserved original when a provider requires native provenance, verify any required provider labels before publication, and follow the provider's applicable usage terms.

## Pinterest live publishing

Connect an approved Pinterest app and obtain an account-authorized OAuth token with pin creation and board access. Read scopes are needed for the supplemental read features you use. Add the token as PINTEREST_ACCESS_TOKEN on the host and configure the destination board. If Pinterest supplies a token with an expiration, replace it on the host and restart before expiration. The studio uses an externally issued access token and does not operate an OAuth login or refresh flow. Trial and Standard app access differ in visibility and limits. [Pinterest OAuth and scopes](https://developers.pinterest.com/docs/getting-started/set-up-authentication-and-authorization/) · [Access tiers](https://developers.pinterest.com/docs/key-concepts/access-tiers/)

Turn off Dry run in Settings when you are ready to authorize live requests. Verify every queued approval and board before switching modes, including approvals previously simulated. A scheduled or manually started publish job claims approved items before sending. The system records a single external ID per successful pin and applies the daily ceiling to published and ambiguous attempts. Pinterest rate limits defer the queue. Definitive errors require review after correction. [Pinterest creation guide](https://developers.pinterest.com/docs/work-with-organic-content-and-users/create-boards-and-pins/) · [Pinterest rate limits](https://developers.pinterest.com/docs/reference/rate-limits/)

If a delivery is uncertain, inspect the intended board using Pinterest. Record the existing Pinterest ID when found. Otherwise confirm that it is absent and approve the draft again if you want it sent. A timeout or interrupted claim does not trigger an automatic repeat.

## Cloud deployment and GitHub Actions

1. Run a single always-on service on a host with a durable local/block volume. Mount the volume at /data and make it writable by container UID 10001. The SQLite database, history, configuration, lock files and artwork all share this volume. Use one service instance and a single attached writable filesystem.
2. Generate two independent secrets with Python's secrets.token_urlsafe(32). Set PIN_ADMIN_PASSWORD and PIN_JOB_TOKEN in the host secret manager. For a private Docker Compose host, create .env from the example and supply the two values there. Compose mounts the named studio_data volume and binds the published port to loopback.
3. Build and start the service with docker compose up -d --build. Put an HTTPS reverse proxy or the managed host's HTTPS ingress in front of it and preserve the Authorization header. The service serves the dashboard and job endpoints at the origin root. Sign in with username studio and PIN_ADMIN_PASSWORD. Keep the Compose volume when replacing containers. The HTTPS URL is required for dashboard form cookies and runner requests in cloud mode.
4. On the repository's default branch, create the GitHub Actions secret PIN_JOB_TOKEN with the matching token. Set the repository variable PIN_STUDIO_URL to the HTTPS origin, with no subpath. In Actions → Pinterest automation, run tick manually with the service in dry-run mode. Once the job is visible on the dashboard, set PIN_AUTOMATION_ENABLED to true to enable scheduled dispatches. [GitHub Actions secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)
5. Manage the IST schedule in the dashboard. GitHub Actions sends a wake-up every 30 minutes at minute 7 and 37 UTC. Each tick catches up due slots in the current IST day. Manual generate fills the remaining daily draft quota. Manual publish uses the remaining daily publishing quota immediately, subject to approval, mode and pause settings.

GitHub schedules may run late or be dropped. The two wake-ups per hour are intentionally offset from the top of the hour. The scheduled workflow bounds its wait, after which the saved job continues on the host. Review the dashboard for final outcomes. Manual runs wait longer and report failure if completion cannot be verified. Rerunning the same GitHub run checks the same durable job ID. Submit a new manual run for new work after correcting a failed job. Public repositories can lose scheduled triggers after prolonged inactivity. [GitHub scheduled event](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

The runner does not hold the Pinterest token, inference keys, SQLite database or artwork. Persistent storage avoids transferring screenshots, masters or approval history through GitHub Actions artifacts or caches. Monitor host volume capacity and configure independent retention and storage backups. At an example average of 5 MiB per draft, five drafts per day use about 750 MiB in a 30-day month before backups and regeneration. Actual file sizes vary, particularly with 8K and retained originals.

### Backup and restore

Stop the writer service for maintenance and run python -m pinengine backup PATH_TO_NEW_DIRECTORY with PIN_DATA_DIR pointing to the mounted data. The destination must be outside the active data directory and must not already exist. Transfer the resulting SQLite and artwork snapshot together to private storage. Filesystem backup or volume snapshot scheduling belongs on the host.

Restore to a fresh volume with the service stopped. Place studio.sqlite3 and artwork/ directly under the configured data root and confirm the service account can write them. Keep scheduled dispatch disabled and withhold the Pinterest token until you have compared the restored history with the destination boards. A snapshot can predate a successful upload. Reconcile or remove restored approvals for pins created since the snapshot before enabling live publishing. Resume with a dry-run tick.

### Operational boundaries

Pin Studio provides one shared operator identity. Keep the dashboard behind HTTPS and restrict access to the people who can approve, publish, change spending or configure trusted inference hosts. Use a single persistent service. Processing speed depends on 4K/8K dimensions, host memory and provider latency. The near-duplicate check scans the stored history and can reject a batch when an editorial category has limited variation. Pinterest board management in the dashboard configures destinations for this studio. Create and manage remote board objects on Pinterest.

The cloud workflows and provider integrations are designed to be exercised without exchanging live credentials during CI. To activate a deployment, supply a host, durable volume, HTTPS origin and scheduler token. Supply the Pinterest OAuth token and valid board IDs only for live publishing or Pinterest reads. Supply provider credentials, model IDs and a budget only for paid inference.

