# Battlefront chatbot development toolkit

This toolkit helps trace the guest gateway and prepare offline language evaluations. FastAPI forwards messages to the sibling Laravel app, where routing, language selection, authorization, and the evaluator live.

## Graphify

From the chatbot-language checkout, use Graphify 0.9.102 or a compatible version:

```powershell
graphify update . --no-cluster
graphify cluster-only . --no-label
graphify query 'chatbot test_chatbot_forwards_the_message_and_context_as_a_guest'
graphify query 'ChatbotLanguage EvaluateChatbot' --graph ../battlefront-capstone/graphify-out/graph.json
```

Run the first two commands again after source changes. They build the local graph and HTML without model labeling. Graphify follows the checkout's ignore rules. Keep the sibling capstone graph separate.

## Codex MCP

Open Codex from this project root. Its project config declares two local MCP connections:

- `chatbot-toolkit` searches either existing Graphify index, validates synthetic cases, summarizes offline reports, and points to the Laravel entry points for improving chatbot behavior. It runs with an isolated MCP SDK through `uv`.
- `capstone-boost` uses the existing Laravel Boost server in the adjacent `battlefront-capstone` checkout. It exposes application information and Laravel documentation search. It requires `php` on `PATH` and the capstone's Composer dependencies.

Start a new Codex session after editing the MCP configuration. For example, ask Codex to trace `ChatbotLanguage` in the capstone graph and identify which offline case would demonstrate a Hiligaynon routing issue.

## Offline evaluation

The repeatable baseline uses a disposable SQLite catalog seeded with synthetic products.
From the Python checkout, run:

```powershell
uv run python .chatbot-toolkit/run_offline.py --capstone ../battlefront-capstone --report baseline.json
```

Use `--dataset` for an alternate synthetic corpus and `--split` to select development or held-out cases. Keep full reports local for review. The runner prints the redacted summary, both checkout revisions, and the dataset and catalog fingerprints. The GitHub workflow can run this benchmark against a pinned Capstone commit. Configure a read-only `CAPSTONE_READ_TOKEN` if the sibling repository requires authenticated access.

From chatbot-language in PowerShell, with the project virtual environment and a prepared local capstone database:

```powershell
$toolkit = (Resolve-Path .chatbot-toolkit).Path
$python = (Resolve-Path .venv/Scripts/python.exe).Path
$dataset = Join-Path $toolkit 'cases.json'
$report = Join-Path ([System.IO.Path]::GetTempPath()) ("battlefront-chatbot-offline-" + [guid]::NewGuid() + ".json")
& $python "$toolkit/evaluate.py" validate $dataset
if ($LASTEXITCODE -ne 0) { throw "Fix the dataset before evaluating." }

Push-Location ../battlefront-capstone
try {
    php artisan chatbot:evaluate --no-interaction --no-ansi --dataset=$dataset |
        Set-Content -LiteralPath $report -Encoding UTF8
    $evaluationExit = $LASTEXITCODE
} finally {
    Pop-Location
}
& $python "$toolkit/evaluate.py" summarize $report
Write-Output "Laravel exit $evaluationExit. Local report: $report"
```

Laravel can emit a valid report and exit 1 when a case fails. Read the summary and inspect failed checks by case ID. The summary's exit status describes whether it read a valid report. The JSON summary carries the actual case verdicts.

The validator supports the Laravel fixture format, including expected turn state, multipart expectations, and content checks. Write only synthetic public messages and use `en`, `tl`, `ceb`, or `hil` for the expected final reply. Keep paraphrases of one family in a single split. Laravel still validates the imported cases and owns the evaluation results.

For a handoff, record the capstone revision, dataset hash, case ID, expected language or behavior, failed check, and relevant code path. Use Laravel's hash-bound review format for fluent-speaker judgments of naturalness. The starter cases have provisional language labels and no fluent-speaker sign-off.

Use `chatbot:evaluate-retrieval --dataset=PATH` from Capstone to score frozen public candidate snapshots.
Each row has `id`, `relevant_product_ids`, `algolia`, and `qdrant`. Include an ordered `sql` list for every row when comparing SQL.
Use `language` (`en`, `tl`, `ceb`, `hil`, or `mixed`) and `scenario` (`exact`, `discovery`, or `budget`) to get cohort metrics.
Mark deliberately unanswerable queries with `expected_no_match: true` and an empty relevance list. Use hit@1 for exact models and precision@5 for discovery. The reported RRF ranking combines Algolia and Qdrant.

For an approved provider smoke test, run `php artisan chatbot:evaluate --live --require-generated --dataset=PATH --max-provider-calls=9` from Capstone with up to three synthetic public turns. The command emits its report and returns a failure when all replies use fallback. Inspect the recorded generation and review outcomes before interpreting live results.

Set `expected_turns[].reply_path` to `generated` to require a delivered Gemini answer on a specific turn, `deterministic` for an application reply with zero text calls, or `fallback` for an application reply after a text call. Repeated runs report latency by run, reply path, and stage status. A later run can reuse caches, so describe this as first versus repeated execution unless the environment's cold and warm conditions were controlled.

In a completed fluent-speaker review packet, fill `claims_supported` with one boolean per factual claim in the delivered reply, including its displayed facts. Use an empty list for a reviewed reply with no factual claims and leave the field blank for an unreviewed claim list. The evaluator reports factual support and its denominator separately from the case-level `grounded` verdict.

The local Codex skills, agent roles, and reference index are checkout-specific. If installed, the research notes are under `references/`.

Run the gateway and helper tests together with `uv run pytest tests .chatbot-toolkit/test_evaluate.py`.

## Language hint evaluation and staging

### Public dialogue suggestions

The private `POST /internal/v1/dialogue-hint` route accepts versioned features from Laravel. Inputs contain cue IDs,
a language code, public topic labels, and a product-reference count bucket. Laravel verifies each suggested action
against the current conversation and fetches fresh facts through its existing resolvers. The public guest proxy keeps
its existing message, context, and choice fields.

Use the pinned public fixture catalog containing the Sagay branch, the AMD Ryzen 7 5800X product, and PC Builder
help. From the sibling Capstone checkout, use PowerShell to capture a baseline. The evaluator can return exit 1 for
the purposely unresolved turns and still emit a complete JSON report.

```powershell
$env:CHATBOT_DIALOGUE_REPAIR_ENABLED = 'true'
$dataset = '../chatbot-langauge/.chatbot-toolkit/dialogue-cases.json'
$baseline = Join-Path $env:TEMP 'battlefront-dialogue-baseline.json'
$replay = Join-Path $env:TEMP 'battlefront-dialogue-replay.json'
$candidate = Join-Path $env:TEMP 'battlefront-dialogue-candidate.json'
php artisan chatbot:evaluate "--dataset=$dataset" --no-interaction | Set-Content -Encoding utf8 $baseline
Push-Location ../chatbot-langauge
uv run --group evaluation python -m app.dialogue_experiment $baseline .chatbot-toolkit/dialogue-labels.json $replay --provisional
Pop-Location
php artisan chatbot:evaluate "--dataset=$dataset" "--dialogue-hints=$replay" --no-interaction |
    Set-Content -Encoding utf8 $candidate
```

Compare the held-out case IDs in the two reports. Dataset, pipeline, and catalog fingerprints must match. Review
the expected answer checks together with the accepted-suggestion precision and coverage printed by the trainer.
The bundled labels are provisional. A reviewed run requires separate development, calibration, and held-out
conversation families and explicit reviewed labels. It can export a portable checksummed artifact with
`--model PATH`. Provisional runs export replay only.

For approved staging, route the internal path through private TLS ingress. Set `DIALOGUE_HINT_MODEL_PATH` to the
reviewed artifact and set `DIALOGUE_HINT_TOKEN` in Python. In Laravel set `CHATBOT_DIALOGUE_HINT_ORIGIN` to the
private HTTPS origin, `CHATBOT_DIALOGUE_HINT_TOKEN` to the matching secret, and
`CHATBOT_DIALOGUE_HINT_MODEL_VERSION` to the exact artifact version. With dialogue repair enabled, set
`CHATBOT_DIALOGUE_HINT_MODE=observe` to collect aggregate outcomes and latency buckets using
`php artisan chatbot:diagnostics --no-interaction`. Observation leaves customer replies unchanged. Roll back by
setting the mode to `off`. Keep runtime application of suggestions gated on the reviewed quality and latency
criteria in the Capstone audit archive.

Keep the guest proxy behind staging access controls until an independent ingress limiter and trusted proxy
configuration are verified. The Laravel rate limiter sees the gateway's egress IP. The gateway does not forward
caller identity headers.

### Compare the existing hint with scikit-learn offline

Use an independent synthetic corpus with explicit `family` and `split` values for every conversation.
For each training row, record `family` along with the reviewed development marker fields below.
Keep provisional starter cases for smoke tests. Training approval and held-out reply judgments need fluent reviewers.

```powershell
uv run --group evaluation python -m app.language_experiment reviewed-development.json cases.json reference-hints.json candidate-hints.json
uv run python .chatbot-toolkit/run_offline.py --capstone ../battlefront-capstone --dataset cases.json --split held_out --report rules.json --prepare-reviews
uv run python .chatbot-toolkit/run_offline.py --capstone ../battlefront-capstone --dataset cases.json --split held_out --hints reference-hints.json --report reference.json --prepare-reviews
uv run python .chatbot-toolkit/run_offline.py --capstone ../battlefront-capstone --dataset cases.json --split held_out --hints candidate-hints.json --report candidate.json --prepare-reviews
uv run python .chatbot-toolkit/evaluate.py compare rules.json --candidate candidate.json
uv run python .chatbot-toolkit/evaluate.py compare reference.json --candidate candidate.json
```

Add `language` to an `expected_turns` entry to label its expected reply language. Use the private review packets
to judge the actual text, then rerun with `--reviews` to attach completed hash-bound judgments. Check
`regressed_checks` even when the whole-case verdict stays the same. `labeled_turn_hints` counts each labeled
case turn once across repeated runs. Its coverage includes all labeled turns and treats bypassed and abstained
turns as having no hint. Keep reports and review packets local. Candidate output is a replay for evaluation.

### Train and replay the existing language hint

Have fluent reviewers label development marker arrays before training. Each row has
`language`, `markers`, `split: "development"`, and `reviewed: true`.
Use an independent held-out corpus with expected reply languages for the candidate reports.

```powershell
uv run python -m app.language_benchmark train reviewed-development.json language-model.json
uv run python -m app.language_benchmark replay held-out.json hints.json --model language-model.json
uv run python .chatbot-toolkit/run_offline.py --capstone ../battlefront-capstone --dataset held-out.json --split held_out --report candidate-off.json
uv run python .chatbot-toolkit/run_offline.py --capstone ../battlefront-capstone --dataset held-out.json --split held_out --hints hints.json --report candidate-on.json
uv run python .chatbot-toolkit/evaluate.py compare candidate-off.json --candidate candidate-on.json
```

The offline runner uses `en,tl,ceb,hil` by default. Pass the same `--hint-languages` value to every arm when evaluating a subset. Direct Artisan replays use Laravel's `CHATBOT_LANGUAGE_HINT_LANGUAGES` setting and require an explicit allowlist to apply a hint.

Set Python's `LANGUAGE_HINT_MODEL_PATH` to the reviewed artifact and configure the same server-only token in Python's `LANGUAGE_HINT_TOKEN` and Laravel's `CHATBOT_LANGUAGE_HINT_TOKEN`. Put the internal route behind a private TLS ingress and set `CHATBOT_LANGUAGE_HINT_ORIGIN` to that origin. Pin the artifact's version in `CHATBOT_LANGUAGE_HINT_MODEL_VERSION`. Use `CHATBOT_LANGUAGE_HINT_MODE=observe` with the intended `CHATBOT_LANGUAGE_HINT_LANGUAGES` to collect timings and decisions before changing replies. Use `enabled` only after the quality and latency gates pass, and use `off` for immediate rollback. The guest proxy uses its own `CAPSTONE_BASE_URL` and remains available without a language model.

### Battlefront release evaluation

The benchmark pairs Capstone's 200 regression cases with 104 Python toolkit cases. The toolkit cases have explicit families and partitions, with provisional language labels.

```powershell
uv run python .chatbot-toolkit/run_offline.py --capstone ../battlefront-capstone --dataset .chatbot-toolkit/benchmark-cases.json --include-capstone-regression --report baseline.json
```

Use the held-out split of `benchmark-cases.json` for the three-arm hint comparison. Use `evaluate.py prepare-hint-reviews` on the held-out rules report and obtain the reviewer confirmations before running `compare-hints`. Its per-language cohorts report whether 30 eligible turns, 20 accepted hints, 95% precision, a five-point reply-accuracy gain and zero protected-preference errors were demonstrated. A small or unreviewed cohort stays unqualified.

From Capstone, use a dedicated staging environment with a frozen synthetic catalog, an isolated Gemini project, `APP_ENV=staging`, `CHATBOT_STAGING_EVALUATION_ENABLED=true`, and the existing approved catalog generation and review flags. Confirm the evaluation project's active limits before sending requests. The staging comparison profile pins the selected model, turns off external retrieval for both arms and leaves the normal chatbot configuration intact. Use the synthetic catalog fixture for `Benchmark Atlas GPU` and a matching open branch fixture.

```powershell
$dataset = '../chatbot-langauge/.chatbot-toolkit/staging-cases.json'
$base = @('--env=staging', '--no-interaction', '--live', '--staging-comparison',
    '--require-generated', "--dataset=$dataset", '--catalog-version=synthetic-v2',
    '--model=gemini-3.5-flash-lite', '--prepare-reviews')
php artisan chatbot:evaluate @base --split=development --max-provider-calls=9
php artisan chatbot:evaluate @base --split=held_out --runs=3 --max-provider-calls=108 > baseline.json
php artisan chatbot:evaluate @base --split=held_out --runs=3 --max-provider-calls=108 --live-language-hint > candidate.json
```

Set the same language allowlist for the baseline and candidate. Run the candidate command first with the helper in `observe`, then repeat with `enabled` for the reviewed languages. Save the two reports under separate private filenames. The comparator counts skipped eligible turns separately from timed calls. An all-skipped run reports no p95 and does not satisfy the latency gate. Use `compare_live.py baseline.json candidate.json` to compare the reports and see Python p95, reply-path p95, tokens and reply language changes. Keep the reports and review packets local. An evaluator failure can still produce a JSON report with per-case diagnostics. Staging results, reviewer approval and a separate representative latency run are required before customer rollout.

Research references for this workflow include the [LinCE benchmark](https://aclanthology.org/2020.lrec-1.223/), [scikit-learn grouped validation](https://scikit-learn.org/stable/modules/cross_validation.html#stratifiedgroupkfold), [Qdrant rank fusion](https://qdrant.tech/documentation/search/hybrid-queries/), [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits), and [RAGTruth claim annotation](https://aclanthology.org/2024.acl-long.585/).
