# ContentIQ security and quality review

Reviewed on 12 December 2026 on `review/hardening`, starting at `69f37d2`. The changes target a local synthetic demo. The latest suites passed with 195 backend tests and 68 frontend tests. Final package audits reported zero known vulnerabilities. **Keep the stack on a trusted machine.** Anyone with direct API access can still act on any creator. Before upgrading, [back up and migrate the MLflow store](setup.md#upgrading-tracking), rebuild images, rebuild features and retrain. The old pickle classifier is ignored.

## Live Gemini verification

On 12 December 2026, one submission from Chrome completed the full recommendation flow with the real Gemini client on `5fb47c6`. I used a disposable Compose database and synthetic creator history. The app loaded its configuration through the Compose environment file and the normal backend settings loader. A first attempt with only the root file mounted as the backend settings file reached the missing-key check before any provider call. The normal two-source configuration worked. The API used a disposable database override and `LLM_PROVIDER=gemini`. I did not inspect credentials, print configuration values or record prompts or generated text.

| Check | Result |
| --- | --- |
| Preparation | Ten synthetic creators, 800 posts, 2,400 snapshots, 21 baselines, 800 real MiniLM embeddings and 719 labeled rows. Training produced a native classifier. This small fixture scored 0.6266 ROC-AUC and 0.3761 Spearman and missed the all-niche SHAP check. It was used for integration testing only. |
| Browser and provider | A creator with an empty recommendation history loaded the leaderboard. One click on Generate Recommendation produced three live Gemini calls and three nonempty, validated candidates with no retries. The request returned HTTP 201. |
| Ranking and persistence | LightGBM scored the candidates 0.015520, **0.375495** and 0.013974. The second candidate won. The stored score matched the maximum and exactly one new record appeared with status `proposed`. These scores are ranking signals, not calibrated probabilities. |
| Feedback | Chrome displayed the recommendation, score and rationale. Mark Actioned returned 200. The same ID, text, score and updated status appeared in history. The actioned card persisted across navigation. |
| Restart | PostgreSQL held one actioned record with nonempty idea, rationale and posting window. After stopping the live instance and restarting the API with the mock provider, the record remained actioned. Switching it to dismissed and back to actioned persisted in history without another Gemini call. |

### Findings and regression checks

- **Medium** in [gemini_client.py](../backend/llm/gemini_client.py). HTTP failures already had a generic 502, but the internal error and its formatted traceback could include raw provider metadata. The client now includes only the SDK error class in its message and suppresses automatic exception chaining. A fake SDK failure with a sentinel verified the redaction in `test_provider_error_does_not_expose_sdk_details`. No credential disclosure was observed during the live run.
- **Low** in the same client. The missing-key message pointed only to the backend file. It now identifies the root Compose file, container recreation and the native backend file. `test_missing_key_explains_both_configuration_locations` checks both setup paths.

Both new tests failed before the fixes. The baseline was 193 backend and 68 frontend tests. After the fixes, 195 backend and 68 frontend tests passed. No successful generation logic, route contract, schema, default or dependency changed. The two error paths were tested with controlled failures. I did not repeat the live request after the error-only changes or test live quota exhaustion, billing, provider outages or other models.

### Live check commands

The temporary harness ran in a clean mirror of tracked files. The live Compose override supplied the normal root environment file, a disposable database configuration taking precedence, a read-only backend settings mount and a temporary observer directory. The observer delegated to the actual Gemini client and ranking function, counting calls and checking scores without substituting responses. The Chrome harness used the real UI and HTTP endpoints. These harnesses stayed outside Git. The commands below use the temporary directory variable `D` and omit log redirections.

```bash
docker compose up --build -d
docker compose exec -T api alembic upgrade head
docker compose cp ./synthetic_data api:/tmp/synthetic_data
docker compose exec -T -w /tmp/synthetic_data api python -c 'import generator as g; g.cfg.USERS_PER_NICHE=2; g.cfg.MIN_POSTS_PER_USER=g.cfg.MAX_POSTS_PER_USER=80; g.cfg.API_BASE_URL="http://127.0.0.1:8000"; g.run()'
for step in compute_baselines generate_embeddings build_features train_model; do
  docker compose exec -T -e HF_HUB_OFFLINE=1 -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 api python scripts/$step.py
done
docker compose stop api
docker compose -f docker-compose.yml -f "$D/normal.yml" run -T --rm --no-deps --name "$COMPOSE_PROJECT_NAME-live" -p 127.0.0.1:8000:8000 \
  -e LLM_PROVIDER=gemini -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e HF_HUB_OFFLINE=1 api \
  sh -c 'exec python -c "exec(open(\"/probe/observe.py\").read())" >/dev/null 2>&1'
# In a second shell
node "$D/live.mjs"
docker compose exec -T db psql -U contentiq -d contentiq -Atc "SELECT status, count(*), round(max(predicted_score)::numeric,6), bool_and(length(rationale)>0 AND length(idea_text)>0 AND length(best_time)>0) FROM recommendations GROUP BY status"
docker stop -t 8 "$COMPOSE_PROJECT_NAME-live"
docker compose start api
docker compose exec -T -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e HF_HUB_OFFLINE=1 api pytest -q
docker compose exec -T frontend npm test
```

## Follow-up on the review branch

The follow-up started at `309d35d`. The original review results below remain as historical measurements. That run passed **193 backend tests and 68 frontend tests**. TypeScript, the production build and npm audit also passed. No new dependencies, application schema changes or migrations were required.

| Severity | Finding and change | Verification |
| --- | --- | --- |
| Medium | A 429 from `POST /recommend` fell through to a generic error containing the raw server detail. [StatusMessage.tsx](../frontend/components/StatusMessage.tsx) now says “Recommendation limit reached. Wait 60 seconds before trying again.” This uses the API's fixed 60-second wait. | The [page test](../frontend/app/recommend/__tests__/page.test.tsx) supplies a raw message with a 429 and `Retry-After: 60` and checks the visible alert. Chrome displayed the same text on an intercepted response. The backend quota test checks rejection, the header and expiry with a controlled clock. |
| Low | The production [host allowlist](../backend/app/main.py) included a test-only hostname. [Tests](../backend/tests/client.py) now connect as localhost. | `test_host_header_is_limited_to_local_and_compose_names` and a direct HTTP request confirmed that `Host: testserver` returns 400. The four supported names pass the endpoint test. |
| Medium | A generation request surviving a route change could overwrite a newer recommendation for the same creator. The original navigation test only unmounted the entire tree. The [page](../frontend/app/recommend/page.tsx) invalidates pending generation on unmount. Completed cards persist in the provider, and feedback still updates the matching card ID. | Reproduced the stale card with 67 frontend passes and one failure. After the fix, both navigation cases passed, including the old response arriving last. Chrome verified that a completed card survived a History round trip. |
| Medium | A fresh setup could overwrite an existing environment file, leave the database password inconsistent, select Python 3.14 without a wheel for the pinned NumPy, or start ingestion while Uvicorn was loading. | The [README](../README.md#setup) now warns against overwriting credentials, explains both password fields, uses Python 3.11 and retries the health check. A Python 3.14 binary-only dependency check failed on NumPy 2.2.1. The 3.11 install and generator passed. An early HTTP connection reset and a later successful health check confirmed the readiness gap. |
| Low | The supported browser origin was easy to miss. The README now calls out `http://localhost:3000` and explicitly excludes `http://127.0.0.1:3000`. The origin policy was preserved. | The localhost preflight returned 200. The numeric loopback UI loaded but its API access failed in Chrome. Its preflight returned 400 and direct cross-origin recommendation POST returned 403. |

### Fresh Compose run

I used a separate project and a clean copy of Git-tracked files with the standard Compose services and no override. I ran `down -v` against the disposable baseline stack, verified removal of both volumes and checked that there was no existing feature table or classifier. The new configuration used the example template, a throwaway password in both fields and host PostgreSQL port 55439 because 5432 was occupied. Docker reused build layers. I did not open or copy any private environment files.

1. All four services started. PostgreSQL and MLflow became healthy. Alembic applied all three migrations. The health endpoint reported a connected database.
2. The host generator posted through HTTP. SQL verified 125 creators, 21,784 posts, 65,352 snapshots, no future captures, 268 baseline rows and 21,784 populated embeddings. The feature table had 39 columns and 20,571 labeled rows.
3. Training used 16,062 training rows and 4,063 test rows. ROC-AUC was **0.7533** against a 0.5068 baseline. Average precision was 0.6522. All five SHAP checks passed. Spearman was **0.3495** against 0.0149, below the 0.40 target. The regressor remains unused for serving.
4. MLflow reported version **3.18.1**. Run `14c5562f6ecd45098fbeed31afc670ca` finished in `contentiq-capture-aware-v1`. The logged input hash matched the feature table. I downloaded the summary, SHAP CSV, PNG and both native model packages through the tracking client. The classifier matched the serving file byte for byte. These were temporary review volumes.
5. The README creator query returned ten creators. Direct HTTP checks covered health, Swagger, content, Insights, custom scoring, recommendation creation, dismissal and persisted history. Headless Chrome exercised the real UI and API with mock generation, including score clearing on edit, marking actioned and navigating away and back. Only the browser's 429 case used an intercepted response.
6. No developer home-directory paths were present in this report or the inspected PR description. Documentation links resolve to repository files. A filename-only check of tracked files and a pattern scan found no private environment files, generated datasets, caches, model binaries or recognizable key formats. This is a limited scan, not a guarantee that every possible secret format is covered.

The test checkpoints were 193 / 66 at baseline, 193 / 67 after the rate message, host and setup updates, and 193 / 68 after the navigation fix. The final run used the Compose services against the throwaway database. This earlier run used the mock provider. The [live Gemini check](#live-gemini-verification) followed separately. Real creator data, provider-specific quotas and sustained concurrent load remain untested. The local API still has no authentication. The quota remains per process.

### Follow-up verification commands

Run these only in a disposable checkout and isolated Compose project. The first command deletes that project's volumes. The host virtual environment used Python 3.11. The browser and HTTP harnesses were temporary scripts outside the repository. The original review's scripts below show the corresponding flows.

```bash
docker compose down -v
cp .env.example .env
# Set matching temporary credentials and an unused host DB port before startup.
docker compose up --build -d
docker compose exec -T api alembic upgrade head
python3.11 -m venv synthetic_data/venv
source synthetic_data/venv/bin/activate
pip install -r synthetic_data/requirements.txt
curl -fsS --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8000/health
PYTHONUNBUFFERED=1 python synthetic_data/generator.py
docker compose exec -T api python scripts/compute_baselines.py
docker compose exec -T api python scripts/generate_embeddings.py
docker compose exec -T api python scripts/build_features.py
docker compose exec -T api python scripts/train_model.py
docker compose exec -T db psql -U contentiq -d contentiq -c "SELECT u.id, u.niche, ch.platform, count(c.id) AS posts FROM users u JOIN channels ch ON ch.user_id = u.id JOIN content c ON c.channel_id = ch.id GROUP BY u.id, u.niche, ch.platform ORDER BY posts DESC LIMIT 10;"
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U contentiq -d contentiq < synthetic_data/validate.sql
docker compose exec -T mlflow mlflow --version
curl -fsS http://localhost:5001/health
docker compose exec -T api python - < "$D/verify.py"
"$D/tree/synthetic_data/venv/bin/python" "$D/verify_http.py"
node "$D/browser.mjs"
docker compose build frontend
docker run --rm -e NEXT_TELEMETRY_DISABLED=1 "$COMPOSE_PROJECT_NAME-frontend" sh -ec 'npx tsc --noEmit && npm run build && npm audit'
docker compose exec -T api pytest -q
docker compose exec -T frontend npm test
git diff --check main
```

## Original findings and verification

Severity describes impact in this project. High covers potential code execution, unauthorized changes, losing data or invalidating an evaluation. Medium covers incorrect responses, cost or reliability. Low covers narrower test, documentation and tooling gaps. Test names below identify pytest cases without the `test_` prefix or the relevant Vitest file. Manual checks are detailed below.

| Severity | Location and impact | Change | Evidence |
| --- | --- | --- | --- |
| High | `docker-compose.yml` published unauthenticated services beyond the host and passed unrelated settings to Postgres. Its shell health check interpolated configuration. | Bind all four ports to [IPv4 loopback](https://docs.docker.com/engine/network/port-publishing/), pass only the three DB settings and quote shell variables at runtime. | Compose config assertions and service checks below. |
| High | `app/main.py` relied on CORS for browser writes. A simple POST could mutate data, and arbitrary Host headers were accepted. | Check browser Origin on POST, limit hosts to local and Compose names. CLI requests without an Origin still work. | `browser_writes_require_a_local_origin` and `host_header_is_limited_to_local_and_compose_names`. |
| High | `tests/conftest.py` cleaned up by comparing shared user IDs. Another writer's data could be deleted and fixed test IDs could collide. Alembic treated URL percent escapes as interpolation. | Private migrated schema per suite, generated IDs and URL escaping in `migrations/env.py`. No revision changed. | Two concurrent suite runs, migration with an encoded password and public row checks. |
| High | `app/main.py` and `schemas.py` left payload bytes and the metric list unbounded. Out-of-range counts, non-finite floats, NUL and invalid binary inputs could become database or response errors. | Count streamed bytes, bound lists and IDs, validate stored values, omit input and context from 422 responses. | `body_limit_and_read_id_limits`, `ingest_bounds_before_database_writes` and `invalid_float_and_binary_input_return_validation_errors`. |
| Medium | `app/crud.py` checked then inserted. Concurrent duplicate requests could produce 500. | PostgreSQL conflict handling preserves create-or-return for user/channel and 409 for duplicate content, rolling back the entire request. | `concurrent_create_or_return_and_content_conflict` checks four writers and a rollback. |
| High | `app/insight_service.py` put creator-specific counts on a shared niche object. The clustering cache missed topic and other summary edits. | Build a response per creator and fingerprint IDs with every summary input. | `200_response_shape_with_clustering_stubbed` verifies the shared object stays unchanged. `cluster_cache_invalidated_when_feature_rows_change_with_same_embedding_count` changes only the topic. |
| Medium | `app/insight_service.py` counted unrelated peers toward the evidence floor. `insight_clustering.py` could return an available result with no reportable cluster. | Count matched platform and format groups only. Return unavailable for empty summaries. | `unrelated_platforms_cannot_supply_the_peer_threshold`, `no_displayable_cluster_is_unavailable` and unconditional seeded no-structure assertions. |
| Medium | `app/leaderboard_service.py` and Insights missed equivalent UUIDs and replaced files with preserved timestamps. Invalid Parquet could return 500. | Canonicalize UUID lookups and check inode, size and nanosecond mtime. Report unreadable data as 503 without the path. | `load_feature_table_reloads_after_file_changes`, `unreadable_table_is_unavailable_without_exposing_path` and uppercase endpoint tests. |
| High | `features/builder.py` and `ml/data_prep.py` could use outcomes unavailable at posting time, let simultaneous posts influence each other, and include pending labels or test-only categories in training. | Require strictly earlier posts and captured outcomes for baselines and winner similarity. Share cadence history across ties, move split ties to test, purge late training labels and fit categories on train only in both training scripts. | `pending_outcomes_and_simultaneous_posts_never_enter_history`, `temporal_split_excludes_pending_labels_and_test_only_categories`, the PCA run and full training. |
| Medium | `synthetic_data/generator.py` could generate future captures. Checks 2 and 4 in `validate.sql` lost zero-count cases. | Generate posts 8 to 365 days ago. Use left joins for both checks. | Zero future captures on the full dataset. A rolled-back fixture showed a creator with zero posts and a post with zero snapshots. |
| Medium | `features/content_features.py` and `app/recommendation_service.py` disagreed about missing durations, used the wrong platform's follower count and divided by zero for empty vector norms. | Align missing buckets and numeric types, use the latest post on the scored platform, and treat undefined similarity as missing. | `nullable_duration_matches_inference_bucket` and `followers_match_scored_platform_and_zero_vectors_are_missing`. |
| High | `ml/idea_scoring.py` deserialized joblib, permitting code execution if the serving file was replaced. Separate category files could disagree with the model. | Load a single [native LightGBM booster](https://lightgbm.readthedocs.io/en/stable/pythonapi/lightgbm.Booster.html), check objective, columns and metadata, and use the same snapshot for every candidate and topic check. | `load_classifier_uses_cache_on_second_call` compares real probabilities and rejects a damaged file. Missing artifact and API smoke tests cover serving. |
| High | `scripts/train_model.py` could overwrite a good model before evaluation or tracking finished. Shared temporary paths could collide, and the logged hash could describe different data. | Read and hash one open file, use unique staging paths in `ml/artifact_io.py` and publish atomically after logging. | `overlapping_writers_use_distinct_temporary_files`, `failed_training_preserves_served_model` and real tracked training. |
| Medium | Single-class splits produced unusable training or undefined ROC-AUC. Missing niches could pass the SHAP summary. Pandas warned on baseline fallback conversion. | Guard both classes in `ml/models.py` and `ml/evaluate.py`, require all five SHAP rows, convert baseline predictions before filling missing values. | `failed_training_preserves_served_model`, `baseline_uses_global_rate_for_unseen_format` and the two dataset sizes below. |
| High | `llm/coach.py` inserted free text directly into instructions. Provider output was insufficiently bounded, signed statistics could pass incorrectly and provider failure details could escape through `routers/recommend.py`. | JSON-quote untrusted data, limit tags and output, validate idea fields and signed values, reject invalid timeouts and return a generic 502. | `untrusted_fields_are_quoted_and_signed_statistics_are_checked`, `generated_idea_bounds`, `invalid_provider_timeout_is_rejected` and `502_when_llm_provider_fails_or_times_out`. The concurrency test now uses a barrier. |
| Medium | Repeated `POST /recommend` calls could consume paid quota. | Lock a rolling per-process Gemini request counter. The mock remains unrestricted. | `gemini_request_limit_is_shared_and_expires` verifies rejection and expiry with a controlled clock. |
| Medium | `frontend/lib/api.ts` let an invalidated GET overwrite new history. The recommendation page and idea panel could display replies for old creators or drafts. | Check promise identity before updating the cache, invalidate pending results on changes and clear obsolete scores. | `apiCache.test.ts`, `userSwitching.test.tsx` including switching away and back, and `TryYourIdeaPanel.test.tsx` with out-of-order replies. |
| Low | The feedback success test asserted only 404. The topic separator documentation disagreed with the parser. | Exercise both updates through persisted history and remove the incorrect warning about slashes in topics. | `feedback_updates_status_and_history_in_both_directions` and `labels.test.ts`. |
| High | Backend, generator, tracking and frontend dependency inventories contained known advisories. | Update affected dependencies and lockfile, upgrade the tracking server and client together, use proxied artifacts, limit MLflow hosts and patch server packaging tools. | Before and after audits, builds, migration, tracking and test runs below. Audit counts do not establish exploitability. |
| Medium | Frontend Docker builds could include other environment variants and resolve dependencies afresh. Google Fonts required network access at build time. | Ignore environment variants and build caches in Git and the image, use `npm ci` and bundle Inter from npm. | `git check-ignore`, an empty production-file sentinel absent from the image, TypeScript and production builds. |

SQL access reviewed in application code uses SQLAlchemy with bound values. The schema DDL in pytest interpolates only a locally generated UUID-based name. I found no request-controlled SQL text requiring a change.

## Compatibility and operations

- The route list and successful JSON shapes are unchanged. [API reference](api-reference.md) documents HTTP 400 for untrusted hosts, 403 for foreign write origins, 413 above 1 MiB, and 422 for more than 1,000 snapshots, lookup IDs above 64 characters or invalid database values. Validation details retain `loc`, `type` and `msg`. Missing or unreadable artifacts return 503. Provider failures return a generic 502.
- Gemini accepts three recommendation requests per rolling minute per process, including failed attempts. A fourth receives 429 with `Retry-After: 60`. Each request can make six provider calls. Timeout must be positive and finite. The mock remains the default.
- There is no PostgreSQL application schema change or new migration. A test role needs CREATE on a disposable database with pgvector. MLflow has its own SQLite upgrade and a new `contentiq-capture-aware-v1` experiment. Existing experiment artifact locations remain separate. Serving requires `backend/data/classifier.txt` with embedded categories. Rebuild features and retrain before using predictions. Legacy joblib and JSON files are ignored.
- Python changes include FastAPI 0.168.0, Starlette 1.10.0, pytest 9.2.0, requests 2.34.2, certifi 2026.11.20, MLflow and mlflow-skinny 3.18.1, opentelemetry-sdk 1.46.1, pyasn1 0.6.5, GitPython 3.2.1, setuptools 84.2.1 and server pip 26.2.1. ML pins include CPU Torch 2.13.0, sentence-transformers 5.6.0, transformers 5.27.1, pyarrow 23.0.1, LightGBM 4.6.0, Pillow 13.0.0 and filelock 4.5.1. Generator requirements align requests and certifi.
- Frontend moves from Next 14 to [Next 15](https://nextjs.org/support-policy) 15.5.29 with React 18 retained, Node 22.12+ in local guidance and Node 22 in CI and Docker. Pins include Vitest 4.1.12, Vite 7.3.8, React plugin 5.2.0, Node types 22.15.30, PostCSS 8.5.23 including Next's override, and variable Inter 5.3.1.
- README, setup, API, architecture, ML, Insights, recommendations, demo, development and limitations docs distinguish the new behavior from historical results. Numeric acceptance thresholds remain informational. No real credentials, user files, training data, model artifacts or package caches were added to Git.

## Original review results

| Check | Observed result |
| --- | --- |
| pytest and npm test | Handover baseline 164 and 62. Initial review suites 193 and 66 in 12 frontend files. The upgraded test container reported 924 deprecation warnings, including 909 from importing SHAP in the new training tests. No warnings were suppressed to get a pass. |
| Build | Clean npm install, Vitest, TypeScript, production build with 9 static pages, and Docker builds for API, tracking and frontend passed. The API build downloaded the real embedding model. |
| npm audit | 12 affected entries originally, comprising 3 critical, 4 high and 5 moderate. Zero afterward, including development dependencies. |
| pip-audit 2.10.1 | 214 package/advisory matches across 16 packages in the original API inventory plus the server pin. Zero in the upgraded inventory of 124 and independently zero across 123 packages in the fresh API image. The stock MLflow 3.18.1 image had 15 matches in pip and setuptools. The patched image had zero across 92 packages. No skipped packages in the final JSON inventories. |
| Full synthetic data | 125 creators, 125 channels, 21,784 posts, 65,352 snapshots, 268 group baselines and 21,784 MiniLM embeddings. SQL returned 25 creators per niche, no row missing a snapshot, no future captures and a minimum of 150 posts per creator. |
| Full training | 21,784 rows by 39 columns, 20,571 labeled. Verified 16,062 train, 4,063 test and 446 excluded at the boundary. Every training post preceded its creator's holdout and every training outcome was captured by that cutoff. |
| Classifier | ROC-AUC **0.7509** versus 0.5068 baseline, above the 0.70 target. Average precision 0.6524. Topic and hook SHAP were higher for matches in all five niches. |
| Regressor | Spearman **0.3435** versus 0.0149 baseline, below the 0.40 target. Kept out of serving. |
| Small dataset | 10 creators, 800 posts, 2,400 snapshots, 21 baselines and 719 labeled rows. ROC-AUC 0.6266, Spearman 0.3761, and the five-niche check failed. The optional PCA run scored 0.6018 and 0.2532. This exercised failure reporting without tuning thresholds. |
| Tracking | A disposable 2.19.0 SQLite experiment survived a 3.18.1 upgrade. The new server recorded the full run as FINISHED with both metrics and the summary, feature importance CSV and SHAP plot. |
| API smoke | Real pgvector, real embeddings, native model and mock LLM. Health, leaderboard, Insights, feedback, history and prediction returned 200. Recommendation creation returned 201, the feedback status persisted, and both scores were in [0, 1]. |

The original Python matches were in certifi, filelock, GitPython, LightGBM, opentelemetry-api, Pillow, pyarrow, pyasn1, pytest, requests, sentence-transformers, setuptools, Starlette, torch, transformers and MLflow. Counts reflect the advisory services during this review. They exclude OS packages, unpublished issues and future dependency resolution. Transitive Python versions are those installed in each tested image.

### Test progression

Each passing pair served as the baseline for the next change. The table records passing checkpoints. Test files and fixes were exercised together.

| Stage | Backend / frontend |
| --- | --- |
| Original, then service exposure and browser origins | 164 / 62, then 165 / 62 |
| Schema isolation, then cache fixes | 165 / 62, then 165 / 63 |
| Request validation, then ingest concurrency | 168 / 63, then 169 / 63 |
| Capture timing, then artifact publication | 172 / 63, then 173 / 63 |
| Frontend dependency upgrade | 173 / 63 |
| LLM validation, quota, then feature snapshots | 183 / 63, 184 / 63, 185 / 64 |
| Python dependency and tracking upgrade | 185 / 64 |
| Draft freshness and tracking image | 185 / 66 |
| Platform context, peer comparisons, feedback and SQL checks | 186 / 66, 188 / 66, 188 / 66 |
| Training guards, host checks and docs | 192 / 66, 193 / 66, 193 / 66 |

One overlapping run before schema isolation had a fixed-ID collision. After isolation both simultaneous backend suites passed. A leakage fixture initially lacked capture times and was corrected. The first npm resolution failed, so the new lock was generated in a clean directory with npm 11 and checked with ordinary `npm ci`. A Google Fonts fetch failed before bundling Inter. MLflow 3's sklearn wrapper logging path failed in the skinny client, so training logs native boosters. The initial Python audit skipped the CPU wheel's local version suffix. The final checks use the upstream release number and audit every installed package explicitly.

## Deliberate limits and unverified work

| Severity | Remaining issue and reason |
| --- | --- |
| High for shared use | No identity, tenant boundary or ownership checks on reads, feedback or ingest. The selector intentionally switches between synthetic creators. A second caller-supplied ID cannot prove identity. A shared deployment needs authentication and server-side ownership mapping before exposure. Loopback, CORS and host checks do not stop local clients or other containers on the network. |
| High for deployment | Compose remains a development setup with reload, bind mounts, privileged database credentials, writable artifacts and no TLS or secrets manager. Use trusted local files and images. The optional PCA experiment writes a joblib artifact that the service never loads. Native models and Parquet must still come from trusted writers. |
| Medium | No global spending cap, ingest rate or storage quota, or pagination. The Gemini counter resets on restart and scales with workers. A shared quota needs a deployment and budget policy. Quoting prompt data and checking numbers cannot establish the truth of free-form output. |
| Medium | Manual refresh remains. A database wipe can leave stale feature files. Matching embedding counts can hide in-place vector edits. Model and feature publication are individually atomic, without a transaction across files or the DB. Invalidation for external writers would need versioned snapshots or coordinated updates. |
| Medium | Latest snapshots of different ages, missing engagement treated as zero, and current followers applied historically limit real-data validity. A future historical feed needs as-of follower and metric snapshots. Per-creator splits measure later posts by the same creators, without a single global time cutoff. Scores are uncalibrated and recency changes with wall time. |
| Low | The three-post Insights and ten-post ranking thresholds, UTC, same-platform account pooling, create-or-return semantics, malformed lookup 404s, no platform-format matrix, unused group baseline table and unserved regressor are retained for compatibility. New platform integrations, scheduled jobs, learning from feedback and real-world model tuning require product or data decisions outside this pass. |

The original review did not exercise Gemini or hosted CI. Both were checked in later runs. Billing, quota behavior at Google, real creator outcomes, sustained multi-worker load, external deployment and upgrades of existing user volumes were not tested. No original private environment file was used in the original review. The MLflow upgrade test used a disposable database.

## Verification commands

Commands below group repeated invocations and omit output redirection except where needed for the next check. All paths were in a temporary mirror. `D` is the review directory, `id` is its random suffix, `A` is the original dependency container and `U` is the upgraded one. The backend working directory in both is `/app`, mounted from the mirror's `backend/`. Values shown are disposable fixtures. The project environment files were excluded from the mirror. The only Compose environment file there was created from the tracked example.

### Isolation and suites

```bash
git switch -c review/hardening
D=$(mktemp -d /tmp/contentiq-review.XXXXXX)
id=${D##*.}
A="ciq-api-$id"
U="ciq-up-$id"
mkdir -p "$D/tree"
git ls-files --cached --others --exclude-standard -z | rsync -r --from0 --files-from=- ./ "$D/tree/"
docker network create "ciq-$id"
docker run -d --name "ciq-db-$id" --network "ciq-$id" --network-alias review-db \
  -e POSTGRES_USER=review -e POSTGRES_PASSWORD=disposable -e POSTGRES_DB=review \
  --tmpfs /var/lib/postgresql/data pgvector/pgvector:pg16
for container in "$A" "$U"; do
  docker run -d --name "$container" --network "ciq-$id" \
    -v "$D/tree/backend:/app" -v "$D:/review" \
    -e DATABASE_URL=postgresql://review:disposable@review-db/review \
    -e POSTGRES_USER=review -e POSTGRES_PASSWORD=disposable -e POSTGRES_DB=review \
    -e MLFLOW_TRACKING_URI=sqlite:////tmp/review-mlflow.db -e HF_HUB_OFFLINE=1 \
    -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 contentiq-api:latest sleep infinity
done
docker exec "$A" alembic upgrade head
docker exec -e DATABASE_URL=postgresql://review:%64isposable@review-db/review "$A" alembic current
(cd "$D/tree/frontend" && npm ci --no-audit)
```

The checkpoint helper below ran after syncing changes, using `api` until the Python upgrade and `up` afterward. The stage argument names the output logs.

```bash
cat > "$D/suites" <<'SH'
#!/bin/bash
set -eu
D=$(dirname "$0")
git ls-files --cached --others --exclude-standard -z | rsync -r --from0 --files-from=- ./ "$D/tree/"
docker exec "ciq-${2:-api}-${D##*.}" pytest -q > "$D/$1.backend" 2>&1 &
b=$!
(cd "$D/tree/frontend" && npm test) > "$D/$1.frontend" 2>&1 &
f=$!
s=0
wait $b || s=1
wait $f || s=1
tail -5 "$D/$1.backend"
tail -6 "$D/$1.frontend"
exit $s
SH
chmod +x "$D/suites"
"$D/suites" cache
"$D/suites" validation
"$D/suites" ingest
"$D/suites" leakage
"$D/suites" leakage2
"$D/suites" artifact
"$D/suites" frontdeps
"$D/suites" llm
"$D/suites" quota
"$D/suites" snapshot
"$D/suites" deps up
"$D/suites" deps2 up
"$D/suites" draft up
"$D/suites" tracking up
"$D/suites" platform up
"$D/suites" peers up
"$D/suites" checks up
"$D/suites" guard up
"$D/suites" host up
"$D/suites" docs up
"$D/suites" final up
```

### Dependency checks and images

The intermediate upgraded container used a temporary wheel cache for slow downloads. The independent API build installed from both committed requirement files without this cache. The npm 11 lock generation ran in a separate temporary frontend directory. Host tooling was Node 22.22.1 with npm 9.2.0. The rebuilt images used Python 3.11.17 and Node 22.24.0.

```bash
docker exec "$U" pip install --index-url https://download.pytorch.org/whl/cpu torch==2.13.0+cpu
docker exec "$U" sh -ec 'pip install --no-index /review/wheels/*.whl && pip install opentelemetry-sdk==1.46.1 && pip check'
docker exec "$U" pip install --dry-run --no-index -r requirements.txt -r requirements-ml.txt -r /review/tree/synthetic_data/requirements.txt
docker exec "$A" sh -ec 'python -m venv /tmp/audit && /tmp/audit/bin/pip -q install pip-audit'
docker exec "$A" /tmp/audit/bin/pip-audit --path /usr/local/lib/python3.11/site-packages
docker exec "$A" sh -c 'pip list --format=freeze | sed "s/+cpu$//" > /review/before.txt; echo "mlflow==2.19.0" >> /review/before.txt'
docker exec "$U" sh -c 'pip list --format=freeze | sed "s/+cpu$//" > /review/after.txt; echo "mlflow==3.18.1" >> /review/after.txt'
docker build -t "ciq-tracking:$id" mlflow
docker build -t "ciq-review-api:$id" "$D/tree/backend"
docker run --rm "ciq-review-api:$id" python -m pip check
docker run --rm "ciq-review-api:$id" python -m pip list --format=freeze | sed 's/+cpu$//' > "$D/image-pins.txt"
docker run --rm ghcr.io/mlflow/mlflow:v3.18.1 python -m pip list --format=freeze > "$D/server.txt"
docker run --rm "ciq-tracking:$id" python -m pip list --format=freeze > "$D/server-final.txt"
for name in before after server server-final image-pins; do
  docker exec "$A" /tmp/audit/bin/pip-audit --no-deps --disable-pip -r "/review/$name.txt" -f json -o "/review/$name.json"
  jq -r '.dependencies[]|select(.vulns|length>0)|[.name,.version,(.vulns|length)]|@tsv' "$D/$name.json"
done
(cd "$D/tree/frontend" && npm audit --json)
(cd "$D/frontclean" && npx --yes npm@11 install --no-audit)
(cd "$D/frontclean" && npx --yes npm@11 install --save-exact @fontsource-variable/inter --no-audit)
(cd "$D/tree/frontend" && npm ci --no-audit && npm test && npx tsc --noEmit && NEXT_TELEMETRY_DISABLED=1 npm run build && npm audit --json)
touch "$D/tree/frontend/.env.production"
docker build -t "ciq-review-frontend:$id" "$D/tree/frontend"
rm "$D/tree/frontend/.env.production"
docker run --rm -e NEXT_TELEMETRY_DISABLED=1 "ciq-review-frontend:$id" sh -ec 'test ! -e .env.production && test ! -e tsconfig.tsbuildinfo && npm test && npx tsc --noEmit && npm run build && npm audit'
git check-ignore frontend/.env.production backend/.env.development frontend/tsconfig.tsbuildinfo backend/.pytest_cache/v/cache
git check-ignore --no-index frontend/.env.local.example backend/.env.example .env.example
```

### Tracking, data and model

The first generator run used a running Uvicorn instance in the original API container. After the upgrade, the full generator targeted a second empty database via a dedicated Uvicorn process. The MLflow server ran on the private network under the alias `mlflow` with the Compose server arguments and a disposable volume.

```bash
docker exec -e MLFLOW_TRACKING_URI=sqlite:////review/legacy.db "$A" python scripts/verify_mlflow.py
docker exec "$U" mlflow db upgrade sqlite:////review/legacy.db
docker exec -e MLFLOW_TRACKING_URI=sqlite:////review/legacy.db "$U" python -c 'import mlflow; assert mlflow.get_experiment_by_name("week1-connectivity-check")'
docker exec -w /review/tree/synthetic_data "$A" python -c 'import generator as g; g.cfg.USERS_PER_NICHE=2; g.cfg.MIN_POSTS_PER_USER=g.cfg.MAX_POSTS_PER_USER=80; g.cfg.API_BASE_URL="http://127.0.0.1:8000"; g.run()'
docker exec "$A" sh -ec 'python scripts/compute_baselines.py; python scripts/generate_embeddings.py; python scripts/build_features.py; python scripts/train_model_pca_experiment.py'
docker exec -e MLFLOW_TRACKING_URI=http://mlflow:5000 "$U" sh -ec 'python scripts/verify_mlflow.py && python scripts/train_model.py'
cat > "$D/zero.sql" <<'SQL'
BEGIN;
INSERT INTO users(id,niche) VALUES ('00000000-0000-0000-0000-000000000001','empty');
INSERT INTO content(id,channel_id,content_type,posted_at)
SELECT '00000000-0000-0000-0000-000000000002',id,'image',now() FROM channels LIMIT 1;
SQL
(cat "$D/zero.sql" synthetic_data/validate.sql; echo; echo 'ROLLBACK;') | docker exec -i "ciq-db-$id" psql -v ON_ERROR_STOP=1 -U review -d review -At
cat > "$D/smoke.py" <<'PY'
from fastapi.testclient import TestClient
from app.main import app
from app.leaderboard_service import load_feature_table
client = TestClient(app)
df = load_feature_table()
uid = df.loc[df.label_overperformer == True, "user_id"].iloc[0]
def check(method, path, status=200, **kw):
    resp = client.request(method, path, params={"user_id":uid}, **kw)
    print(path, resp.status_code)
    assert resp.status_code == status, resp.text[:250]
    return resp.json()
check("GET", "/health")
assert check("GET", "/content")["ranked_posts"] > 0
check("GET", "/insights")
rec = check("POST", "/recommend", 201)
assert 0 <= rec["predicted_score"] <= 1
check("POST", "/recommendations/"+rec["id"]+"/feedback",json={"status":"actioned"})
assert check("GET","/recommendations")["recommendations"][0]["status"]=="actioned"
score = check("POST", "/predict", json={"hook_type":"story","platform":"instagram","content_type":"image","primary_topic_tag":"transformation","sample_caption":"caption"})
assert 0 <= score["predicted_score"] <= 1
PY
docker exec "ciq-db-$id" createdb -U review full_review
REVIEW_DB=postgresql://review:disposable@review-db/full_review
docker exec -e DATABASE_URL="$REVIEW_DB" "$U" alembic upgrade head
docker exec -d -e DATABASE_URL="$REVIEW_DB" "$U" uvicorn app.main:app --port 8000 --no-access-log
docker exec -e DATABASE_URL="$REVIEW_DB" -e MLFLOW_TRACKING_URI=http://mlflow:5000 -e PYTHONPATH=/app "$U" sh -ec 'python -u /review/tree/synthetic_data/generator.py; python scripts/compute_baselines.py; python scripts/generate_embeddings.py; python scripts/build_features.py; python scripts/train_model.py; python /review/smoke.py'
docker exec -i "ciq-db-$id" psql -v ON_ERROR_STOP=1 -U review -d full_review < synthetic_data/validate.sql
docker exec "ciq-db-$id" psql -U review -d full_review -Atc 'SELECT COUNT(*) FROM metrics WHERE captured_at > now()'
docker exec -i "$U" python - <<'PY'
from ml.data_prep import load_labeled_feature_table, temporal_train_test_split
df=load_labeled_feature_table('data/features.parquet')
train,test=temporal_train_test_split(df)
cutoffs=test.groupby('user_id').posted_at.min()
assert (train.posted_at < train.user_id.map(cutoffs)).all()
assert (train.captured_at <= train.user_id.map(cutoffs)).all()
print(len(train),len(test),len(df)-len(train)-len(test))
PY
docker exec -e MLFLOW_TRACKING_URI=http://mlflow:5000 "$U" python -c 'from mlflow import MlflowClient; c=MlflowClient(); r=c.search_runs([c.get_experiment_by_name("contentiq-capture-aware-v1").experiment_id],max_results=1)[0]; print(r.info.status,r.data.metrics,r.data.params["n_train_rows"],r.data.params["n_test_rows"]); print([a.path for a in c.list_artifacts(r.info.run_id)])'
```

### Compose and Chrome

All four services started in a uniquely named Compose project with temporary volumes and ephemeral loopback ports. Health, migrations, MLflow logging, the leaderboard document and both suites passed there. The first HTML check looked for the app name on the root redirect. It passed after targeting the destination directly.

The headless Chrome run used separate instances of the new images on the normal UI and API ports to exercise the real CORS policy against the full dataset. The leaderboard, Insights, score clearing on edit, recommendation creation, feedback and history checks all passed. The browser harness and Playwright were temporary and are not project dependencies.

```bash
(cd "$D/tree" && cp .env.example .env && docker compose config --format json | jq -e '([.services[].ports[].host_ip] | all(.=="127.0.0.1")) and (.services.db.environment|length==3) and (.services.mlflow.command|index("--allowed-hosts")!=null)')
cat > "$D/compose-check" <<'SH'
#!/bin/bash
set -eu
D=$(dirname "$0")
id=${D##*.}
cd "$D/tree"
cat > "$D/isolated.yml" <<YAML
services:
  api:
    image: ciq-review-api:$id
    container_name: ciq-smoke-api-$id
    environment:
      LLM_PROVIDER: mock
      HF_HUB_OFFLINE: "1"
      OMP_NUM_THREADS: "1"
      OPENBLAS_NUM_THREADS: "1"
    volumes:
      - /app/data
    ports: !override ["127.0.0.1::8000"]
  db:
    container_name: ciq-smoke-db-$id
    ports: !override ["127.0.0.1::5432"]
  mlflow:
    image: ciq-tracking:$id
    container_name: ciq-smoke-ml-$id
    ports: !override ["127.0.0.1::5000"]
  frontend:
    image: ciq-review-frontend:$id
    container_name: ciq-smoke-ui-$id
    ports: !override ["127.0.0.1::3000"]
YAML
dc=(docker compose -p "review${id,,}" -f docker-compose.yml -f "$D/isolated.yml")
"${dc[@]}" up -d --no-build --wait --wait-timeout 150
"${dc[@]}" exec -T api alembic upgrade head
"${dc[@]}" exec -T api python scripts/verify_mlflow.py
curl -fsS --retry 10 --retry-connrefused "http://$("${dc[@]}" port api 8000)/health"
curl -fsS --retry 10 --retry-connrefused "http://$("${dc[@]}" port frontend 3000)/leaderboard" -o "$D/ui.html"
grep -q ContentIQ "$D/ui.html"
"${dc[@]}" exec -T api pytest -q > "$D/compose.backend" 2>&1
tail -n 1 "$D/compose.backend"
"${dc[@]}" exec -T frontend npm test > "$D/compose.frontend" 2>&1
tail -n 5 "$D/compose.frontend"
SH
chmod +x "$D/compose-check"
"$D/compose-check"
docker run -d --name "ciq-ui-$id" --network "ciq-$id" -p 127.0.0.1:3000:3000 -e NEXT_TELEMETRY_DISABLED=1 "ciq-review-frontend:$id"
(cd "$D" && npm install --no-audit --no-fund --ignore-scripts playwright-core)
docker run -d --name "ciq-web-$id" --network "ciq-$id" -p 127.0.0.1:8000:8000 -v "$D/tree/backend/data:/app/data:ro" -e DATABASE_URL=postgresql://review:disposable@review-db/full_review -e POSTGRES_USER=review -e POSTGRES_PASSWORD=disposable -e POSTGRES_DB=full_review -e MLFLOW_TRACKING_URI=http://mlflow:5000 -e LLM_PROVIDER=mock -e HF_HUB_OFFLINE=1 -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 "ciq-review-api:$id" uvicorn app.main:app --host 0.0.0.0 --port 8000
docker exec "ciq-db-$id" psql -U review -d full_review -Atc 'select user_id from recommendations limit 1' > "$D/creator"
cat > "$D/browser.mjs" <<'JS'
import {chromium} from "playwright-core"
import {readFileSync} from "node:fs"
const browser=await chromium.launch({executablePath:"/usr/bin/google-chrome",headless:true})
try {
 const page=await browser.newPage()
 page.setDefaultTimeout(90000)
 page.on('pageerror',e=>console.error('Page error',e.message))
 page.on('response',r=>{if(r.url().startsWith('http://localhost:8000/')) console.log(new URL(r.url()).pathname,r.status())})
 const link=path=>page.locator('a[href="'+path+'"]').first().click()
 const button=name=>page.getByRole('button',{name}).click()
 await page.goto("http://localhost:3000/leaderboard")
 await page.getByLabel(/viewing user/i).fill(readFileSync(new URL("creator",import.meta.url),"utf8").trim())
 await page.getByText(/ranked of .* total posts/i).first().waitFor()
 console.log("Leaderboard OK")
 await link('/insights')
 await page.getByText(/What Works For You/i).first().waitFor()
 console.log("Insights OK")
 await link('/recommend')
 await page.getByPlaceholder(/topic/i).fill('transformation')
 const caption=page.getByPlaceholder(/caption or title/i)
 await caption.fill("My own idea")
 await button(/score this idea/i)
 const score=page.getByText(/^\d+%$/).first()
 await score.waitFor()
 await caption.fill("Edited text")
 await score.waitFor({state:"hidden"})
 console.log("Score cleared OK")
 await button(/Generate recommendation/i)
 await button(/Mark actioned/i)
 await page.getByText(/Marked as actioned/i).first().waitFor()
 await link('/history')
 await page.getByText(/^Actioned$/i).first().waitFor()
 console.log("History OK")
} finally {await browser.close()}
JS
node "$D/browser.mjs"
git diff --check main
git status --short
```
