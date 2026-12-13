# Project knowledge in Novex

[Design, workshop parity and architecture](architecture/knowledge.md) · [Class contracts](design/class-contracts/README.md)

## Operator walkthrough

Start `novex` in a project directory on the service computer. Use `/repo` to check the selected folder. The service profile must allow `chat_file_browsing`. Select the chat provider with `/models`. Compiled knowledge works without an embedding model. Opening a project does not import its files.

Suppose `guides/primary.md` says “Orchid gateway listens on port 4321.” and `guides/secondary.md` says “Orchid gateway listens on port 4322.” Use a folder of documents without its own .git entry for two independent sources.

```text
/knowledge ingest guides
/knowledge jobs
/knowledge inspect concepts
/knowledge search Orchid gateway
/knowledge related concepts/gateway
/knowledge read concepts/gateway
Which port should I use for Orchid? Cite the source lines and flag any conflict.
/knowledge gaps
/knowledge remember Orchid decision | Confirmed by the operator. Use 4321 on the primary host.
```

Inspect the exact file list, byte hashes, private destination, provider, endpoint and network origins on the approval card before approving. Declining ends the proposal. A provider change or a local edit invalidates the proposal. The approved model sees the normalized source in isolation. The regular chat provider may subsequently see selected excerpts during a relevant project conversation. Imports consume model tokens separately from ordinary chat. Start small when using a paid endpoint.

The approval returns a job ID. Inspect `/knowledge jobs ID`. For these two documents an extractor might return the concept Gateway, the entity Orchid and two claims with verbatim quotes at line 1. Only when both independent receipts actually contain those terms will Novex generate `concepts/gateway` and `entities/orchid`. Labels depend on the configured model. Use IDs from inspect. The source pages include origin, full checksum, upstream version and claim locations. A defensible answer would identify both ports and cite the respective source pages and lines. The operator's resolution is a separate reviewed finding. A later session in this project can retrieve that finding. Changing the source preserves its ID, increments the page revision and rebuilds its dependents.

### Command reference

The standalone form `novex knowledge ACTION ...` starts or connects to the local service, creates a session scoped to the current directory and submits the same revisioned command. Quote arguments containing spaces or the pipe in your shell. Pending approval exits with code 2 and prints `novex resume SESSION`. A caller can provide `--command-id` to retry submission. Long jobs complete independently of the terminal. Use the interactive form to keep context across operations.

|Interactive command|Effect|
|---|---|
|`/knowledge status`|Show legacy skills, wiki and compiled page counts.|
|`/knowledge init`|Approve an empty wiki or revalidate an existing project. The first import also initializes storage.|
|`/knowledge ingest SOURCE`|One private import approval for a relative file, folder, `repo:subtree`, public HTTPS article, GitHub repository root or YouTube watch URL.|
|`/knowledge jobs [ID]`|Show recent phases, worker activity, usage, failure types and status.|
|`/knowledge retry ID`|Prepare a new scoped approval for failed sources.|
|`/knowledge cancel ID`|Review cancellation. Queued work stops. In-flight requests may finish or incur charges. Publication is fenced.|
|`/knowledge inspect [CATEGORY]`|Browse source, repo, entity, concept, note and question descriptors using plural directory names.|
|`/knowledge search WORDS`|Search the compiled project and existing skill and wiki indexes.|
|`/knowledge read ID` and `/knowledge related ID`|Read a bounded passage or inspect its references.|
|`/knowledge explain`|Explain the last prompt selection within this session.|
|`/knowledge gaps`|List unresolved questions.|
|`/knowledge remember TITLE <pipe> TEXT`|Review a durable note or replace the note with the same normalized title.|
|`/knowledge resolve ID <pipe> TEXT`|Review a proposed gap resolution. Replace <pipe> with the vertical bar character.|
|`/knowledge convert PAGE.md`|Review a copy from the legacy private wiki. Stale copies remain hypotheses.|
|`/knowledge share notes/NAME`|Review a standalone copy of a confirmed note in the global wiki, visible to all projects.|
|`/knowledge delete ID`|Review permanent removal. Retires the project's older compiled generations and orphaned raw evidence.|
|`/knowledge rebuild-index`|Recompute compiled topics and indexes from validated page receipts.|
|`/knowledge rebuild`|Refresh the older retrieval cache. Existing `/wiki` commands keep their original behavior.|

### Configuration

Add the optional `knowledge` object in the operator profile in Novex home. The defaults are below. Invalid options or extra keys fail validation at startup.

```json
{
  "knowledge": {
    "threshold": 2, "workers": 4, "max_sources": 24, "max_bytes": 128000,
    "retries": 1, "timeout": 60, "network": true,
    "pages": 5, "depth": 2, "tokens": 4000, "seconds": 5
  }
}
```

`threshold` applies to both entities and concepts. `workers` bounds one import. `max_sources` bounds files in a repository as well as documents in a batch. `max_bytes` limits source and normalized bytes. `timeout` is the HTTP timeout in seconds. `network` permits proposing public imports, each still requires approval. The provider is a separate configured destination. Retrieval stops at the first page, depth, conservative UTF-8 byte budget or elapsed time boundary. An individual filesystem operation or network read can finish after the deadline.

## Developer walkthrough

|Stage and problem|Implementation and ownership|Acceptance path|
|---|---|---|
|A · preserve the existing harness|The composition root in `bootstrap.py` chooses one factory. The design document maps the three workshop stages.|Trace the same command through every operator client.|
|B · keep evidence readable across restarts|`domain/knowledge/models.py` defines Record, KnowledgeConfig, Claim, Extraction, Source, Page and KnowledgeEvent. `application/ports/knowledge.py` defines KnowledgeRepository and SourceAdapter. `infrastructure/knowledge/repository.py` implements MarkdownKnowledgeRepository, the YAML subset, atomic writes, locks, checksums and indexes.|Round trip frontmatter and reject corrupted files or stale writers.|
|C · compile and promote|`application/knowledge/ingestion.py` contains KnowledgeExtractor. `synthesis.py` groups normalized names, counts distinct original texts, revises pages and emits backlinks. Model reasoning stays attached to each source. Deterministic synthesis retains conflicting statements side by side.|One source keeps its own findings. Two independent sources can promote a term.|
|D · isolate concurrent work|`infrastructure/knowledge/adapters.py` contains ApprovedSources, ArticleText and byte normalization. `jobs.py` implements KnowledgeJobStore. IngestionCoordinator schedules independent tasks and joins them before publication. `infrastructure/workers/dispatch.py` runs one background lane under the existing dispatcher lease.|Cancel before commit, recover a claim, retry a partial import.|
|E · constrain context growth|`application/knowledge/retrieval.py` implements ProgressiveRetriever. It uses the root vocabulary, two category descriptors at most, weighted titles and descriptions, then a visited set for links. Selected source lines are checked against stored normalized evidence.|Query with a small budget and inspect page IDs and line citations.|
|F · separate conversation from evidence|`application/knowledge/manager.py` implements KnowledgeManager. A knowledge query can retain redacted topic words and IDs. A miss can become a gap. Saving answers, correcting a note and resolving a question require review. Generated content never votes for promotion.|Check a later session and a different checkout.|
|G · use one agent loop|`infrastructure/knowledge/factory.py` pins ChatModel and creates the project view. `application/harness/agent_loop.py` handles discovery, planning, approval and result recording. `permission_modes.py` keeps writes gated, `steering_queue.py` resets transient selections. The existing compactor carries recent IDs.|Check operator scope, approval revisions and denied remote calls.|
|H · let operators inspect decisions|`application/harness/knowledge.py` parses commands. CLI commands, terminal and render modules and the React approval card display the same proposal. `infrastructure/observability/opik.py` attaches numeric phases to the originating turn.|Check job events, approval and trace correlation.|
|I · treat content as hostile|Check paths, sizes, hashes, credential patterns, quote anchors and network endpoints. Isolate the provider call from tool execution. A shared note requires its own review.|Test invalid JSON, traversal, credentials and cancellation.|
|J · measure regressions|`tests/integration/test_compiled_knowledge.py` uses a scripted provider. `scripts/evaluate-compiled-knowledge.py` replays a fixed extractive task. `scripts/check-knowledge-ollama.py` uses a real loopback model on two synthetic files.|See the traceability matrix for observed runs.|

### Storage and recovery

Under `~/.novex/projects/<canonical-folder-id>/knowledge`, `CURRENT` identifies the committed directory in `revisions`. Its `metadata.json` covers the page list and file checksums. Under `wiki` are the root index, overview, open questions and category indexes with Markdown pages. Repository pages live at `repos/<id>/ARCHITECTURE.md`. Frontmatter uses one key per line with JSON flow values, a restricted YAML 1.2 subset. Tags and aliases are unsupported. Use the review tools for corrections. Manual edits fail integrity checks.

`raw/<kind>/<source-id>/<sha256>.bin` preserves bytes. For a repository the bytes are a deterministic JSON mapping of paths to base64 file contents. The companion .txt file is the normalized citation surface. Staging stores checked extraction receipts by job and normalized hash. `log.md` records committed generations. The session database stores jobs and typed measurements with separate cursors. A worker restart recovers running jobs, rechecks authorization and consults the current manifest and checkpoints. New writes use a project lock and generation check. A stale writer must retry. A partial batch publishes only validated results and retains the last good version of failed inputs.

To roll back, stop the service, back up the entire project knowledge directory and database, verify an earlier generation's manifest and hashes, then atomically replace CURRENT with that generation ID. Restart and check status. Erasure retires older generations. A copy shared into the global wiki, provider logs, chat history and independent backups have separate lifetimes. Protect Novex home with local account and disk controls.

### Operational limits

* The initial design targets small private projects. A generation rewrites indexes and pages, including unchanged files. Revisions retain their original logical timestamps when unchanged. Storage grows until explicit retention or removal. The project path determines identity, so moving a checkout creates a separate partition.
* Text inputs must be bounded UTF-8. The local PDF adapter is described below. Local SRT and VTT files work without a network service. Public captions depend on the player response and may be unavailable. Redirects, login-required sites and compressed responses fail closed. GitHub uses the public API and a pinned tree with a file cap. It includes extensionless README and license files and skips binary PDFs. Import a smaller local subtree for large repositories.
* Exact quotation checks establish location. They cannot prove a paraphrase, infer every contradiction or verify the truth of the original. Topic merging is lexical. Inspect linked sources before acting. Secret detection is heuristic. Review content before authorizing a provider or sharing it.
* No embeddings are required. Existing optional semantic lookup remains available for the older wiki and skills. The compiled retriever uses lexical and structural evidence.

## PDF and caption imports

Use `/knowledge ingest notes.pdf` for a local document. Review the absolute converter paths in the import card. `infrastructure/knowledge/pdf.py` looks for Poppler in fixed installation directories, reads selectable text first, and runs Tesseract on pages without a text layer. The current OCR language is English. English OCR can misread other languages, tables or small print. If Poppler is absent, an installed pypdf can still extract selectable text. Encrypted PDFs and PDFs longer than 100 pages are rejected. The same source and normalized text byte limits apply to PDFs.

For installations in other locations set `NOVEX_PDFINFO`, `NOVEX_PDFTOTEXT`, `NOVEX_PDFTOPPM` and `NOVEX_TESSERACT` to absolute executable paths in the operator environment and restart. Use an installation under operator control. Review the paths again if they change. Conversion runs under the service account with a private temporary working directory, limited environment, timeout and bounded output. This is a local process boundary. It provides no OS sandbox or memory quota. Only approve PDFs you trust to open with the installed tools. The original file stays in private raw storage and the approved model receives normalized text.

For a YouTube URL, the importer selects an English track if available and prefers a manual track within that language. A missing or empty caption response returns a permanent source failure and skips pointless automatic retries. If the video owner provides a transcript, import the local .srt or .vtt file instead.

## Worker recovery

Each claim gets a fresh attempt ID. A previous worker returning after another dispatcher has taken over cannot commit that job. The generation manifest records the import outcome and failed origins. If the process exits after switching CURRENT but before confirming the database transaction, the next claim can recover the matching generation's original result. Check `/knowledge jobs ID` for incomplete batches and use `/knowledge retry ID` to review only the failed inputs.

## Evaluation record · 13 December 2026

The additional [operations suite](../scripts/evaluate-knowledge-operations.py) asks ten questions about each of twelve synthetic services. It checks the first source, line number, exact evidence, context size and exclusion of a decoy instruction. It repeats all 120 questions after a single port update and checks that only the edited source advances. The offline run passed all 240 checks at the question level. These are retrieval tests using prepared extractions. They do not measure unrestricted model reasoning or large-repository throughput.

```powershell
uv run --frozen python scripts/evaluate-knowledge-operations.py
uv run --frozen python scripts/evaluate-knowledge-operations.py --live 3 --opik --output operations.json
uv run --frozen python scripts/evaluate-knowledge-operations.py --live 3 --judge llama3.2:3b --opik --output independent.json
```

The second command samples three questions for an additional model answer and separate model judgment. It uses Ollama on loopback. Both calls default to qwen2.5:1.5b, so their errors can be correlated. Set `--model` and `--judge` to select different installed models. The judge cannot override a failed exact answer or citation check. This exercises the evaluator’s extraction prompt on retrieved evidence. It does not measure the whole chat loop.

Inspect each sampled case’s `sample` field in the local report to compare the answer and cited line to the expected pair. If the model times out or returns an invalid response, the report records the failing stage and error type. The run continues to score remaining cases and exits unsuccessfully. The optional Opik flag sends outcome flags and metadata to the local Novex project. It omits the sample text. CI runs the offline cases and retains the JSON report for 14 days.

In the first live run the small model misread three line numbers and two values. Supplying the retrieved text with real line breaks and a separate worked example fixed those three samples. Qwen acting as its own judge still rejected one identical value out of three, first on the retry count and then on the port after clarifying the grading instructions. A failed judge check still fails the live command. Keep the deterministic checks enabled and inspect disagreements before drawing conclusions about the model.

The third command uses Qwen to answer and a separately installed Llama 3.2 3B model to judge. This run passed all three samples and the 240 retrieval cases. A separate negative control confirmed the judge rejected a 15 MB answer against a 50 MB reference. Local Opik returned ten sampled traces from the three batches with the expected results and no sample text. The three questions are too few to estimate general accuracy. Run live grading separately from the browser and Docker tests on machines with limited memory.

Run `uv run --frozen python scripts/evaluate-compiled-knowledge.py` from this checkout. The eight synthetic documents and expected answers are in [the dataset](../evals/regression/knowledge.json). The test uses known receipts, one relevant document per query, the existing keyword rank function and a fixed answer extractor for ports, counts, queue and region. All methods use the same answer rule. This measures retrieval and extractive answer selection. It cannot establish general model accuracy or prove prompt injection immunity.

|Method|Top 1|Recall|Mean precision|Answers and citations correct|Mean context bytes|Mean retrieval ms|
|---|---:|---:|---:|---:|---:|---:|
|Direct context in dataset order|1/8|8/8|0.125|8/8|403|0.020|
|Existing keyword rank|8/8|8/8|0.646|8/8|99.6|0.195|
|Compiled wiki|8/8|8/8|1.000|8/8|116.4|58.6|
|Compiled wiki after the port update|8/8|8/8|1.000|8/8|116.4|48.8|

The direct baseline's first result reflects input order. Its answer extractor can still see every line. The byte counts conservatively estimate the input budget for byte-based tokenizers. The wiki used more bytes and time than keyword search on these tiny inputs. Filesystem verification and citations have a cost. Latency varies with local load. One injected instruction was present and was never selected as an answer by the fixed rule. The integration tests separately exercise rejection of tool calls in an extraction response.

An initial replay changed logical timestamps for seven unchanged source pages. Preserving the original acquisition time on byte-identical receipts restored 8/8 expected revisions. The changed page advanced once and the other seven stayed at revision 1. A separate smoke test, `uv run --frozen python scripts/check-knowledge-ollama.py`, used loopback Qwen 2.5 1.5B. The first attempt under load produced one validated document and a timeout. With the shorter schema prompt and separate execution, both documents compiled in 533 reported tokens and the Orchid evidence was retrievable. The small model did not promote a shared topic in this sample. The scripted two-document integration test covers promotion independently.

Local Docker Opik returned the import's 14 closed spans under trace `01a26e5a-1c67-7523-afaa-765e5080b635`. The test checks the approval, tool and compiler phase names, parent trace IDs and omission of the synthetic source text. Reproduce with `HARNESS_TEST_OPIK=1` and the local API on port 5173.
