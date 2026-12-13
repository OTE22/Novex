# Compiled project knowledge · design and reference audit

## A. Requirements and reference revision

Enable an operator to compile evidence once, trace answers back to it and reuse reviewed findings across sessions. Keep private evidence in the project's partition of Novex home. Never import on checkout. Readers need a consistent view during partial failures, upgrades and cancellation.

The [article](https://www.decodingai.com/p/build-llm-wiki-first-principles) and [workshop recording](https://www.youtube.com/watch?v=PJnEdln4AAA) explain the progression from compiling a folder to maintaining a wiki through questions. The direct captions request returned empty. The player transcript was available. Implementation details below come from [the workshop at 623e658bfcce862bb0d68636ae817d373004967c](https://github.com/itsdecodingai/llm-wiki-workshop/tree/623e658bfcce862bb0d68636ae817d373004967c) under the [MIT license](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/LICENSE), copyright 2026 Decoding AI Magazine. Novex implements these ideas independently. The instructions, scripts and example output have different roles. In particular, an adapter mentioned in a walkthrough may be absent from the implementation.

The original implementation column identifies faithful behavior. The Novex column describes the adaptation. The differences column describes intentional engineering changes. The test column identifies the acceptance scenario.

|Feature|Original implementation|Pinned evidence|Novex|Differences|Reason|Verification|
|---|---|---|---|---|---|---|
|Vanilla import|Walk Markdown, skip assets, slug by raw path, limit batches to ten|[workflow](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/01-llm-wiki-vanilla/.agents/skills/01-llm-wiki-vanilla/SKILL.md)|Resolve approved manifest|Stable identity plus byte revision|Detect edits|Incremental reimport|
|Compilation|Source summary, claims anchored to headings, concepts and entities in YAML and bracket links|[templates](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/01-llm-wiki-vanilla/.agents/skills/01-llm-wiki-vanilla/PAGES.md) [source](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/01-llm-wiki-vanilla/examples/wiki-01-ai-engineering/wiki/sources/how-to-integrate-skills-into-mcp-servers-mcp-prompts-vs.md)|Typed extraction and Markdown|Validate line anchors and schema|Reject fictitious locations|Malformed receipts|
|Promotion|Count distinct source pages for both kinds, default two|[counter](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/01-llm-wiki-vanilla/.agents/skills/01-llm-wiki-vanilla/scripts/count_mentions.py) [concept](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/01-llm-wiki-vanilla/examples/wiki-01-ai-engineering/wiki/concepts/agent-memory.md)|Group original evidence by topic|Exclude copied evidence|Avoid inflation|Duplicate evidence|
|Navigation|Sorted root and category indexes, descriptions, browse one or two categories then a few pages and raw last|[builder](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/01-llm-wiki-vanilla/.agents/skills/01-llm-wiki-vanilla/scripts/build_index_md.py) [query](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/01-llm-wiki-vanilla/.agents/skills/01-llm-wiki-vanilla/SKILL.md)|Bounded progressive search|Explicit time, depth and token limits|Predictable context|Retrieval budgets|
|Advanced inputs|Fetch article with curl and parse, shallow clone, YouTube script raises NotImplementedError|[formats](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/SOURCES.md) [article](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/scripts/fetch_article.py) [clone](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/scripts/clone_repo.py) [transcript](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/scripts/fetch_youtube.py)|Constrained HTTPS adapters|Pinned Git tree, transcript input, no shell|Network and execution boundaries|Adapter fixtures|
|Parallel work|One source or repository writer per input returns a receipt, wait for union of touched topics|[orchestrator](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/SKILL.md) [source](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/agents/source_writer.md) [repository](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/agents/repo_writer.md)|Bounded extraction and barrier|Checkpoint validated data|Restart and partial results|Parallel failure and retry|
|Synthesis|Page writers integrate qualifying slugs, overview reads metadata and up to five pages|[page](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/agents/page_writer.md) [overview](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/02-llm-wiki-ingest/.agents/skills/02-llm-wiki-ingest/agents/overview_writer.md)|Merge attributed claims and disagreements|Single deterministic publisher|No concurrent clobbering|Concurrent writes|
|Interactive research|Read architecture before tracing code for a repo note. Count repo notes as evidence alongside sources|[query](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/.agents/skills/03-llm-wiki-interactive/QUERY.md) [counter](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/.agents/skills/03-llm-wiki-interactive/scripts/count_mentions.py) [note](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/examples/wiki-03-ai-engineering-after/wiki/repos/github-decodingai-magazine-building-a-coding-agent-from-scratch-course/how-a-subagent-is-spawned-and-what-the-parent-gets-back.md)|Consult repo page and anchored excerpts|One vote per original repository, zero for notes|Avoid self-corroboration|Repository grouping|
|Learning|Question pointers and notes for requested saves or multi-page answers, grouped indexes|[rules](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/.agents/skills/03-llm-wiki-interactive/CONVENTIONS.md) [skill](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/.agents/skills/03-llm-wiki-interactive/SKILL.md) [index](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/.agents/skills/03-llm-wiki-interactive/scripts/build_index_md.py) [example](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/examples/wiki-03-ai-engineering-after/wiki/questions/2026-08-31-deciding-a-fact-in-memory-has-gone-stale.md)|Redacted pointers and reviewable notes|Explicit authorization for durable assertions|Privacy and authority|Two-session memory|
|Gaps and history|Dated open questions, suggest resolutions, append activity|[gaps](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/examples/wiki-03-ai-engineering-after/wiki/open-questions.md) [log](https://github.com/itsdecodingai/llm-wiki-workshop/blob/623e658bfcce862bb0d68636ae817d373004967c/03-llm-wiki-interactive/examples/wiki-03-ai-engineering-after/log.md)|Track gaps, resolutions, events and generations|Retain earlier versions until deletion|Auditability|Recovery and deletion|

## Architecture decisions

The existing bootstrap composes ChatModel, registries, AgentHarness and the session store. Every adapter submits revisioned commands through agent_loop. The context manager and steering queue own prompt reconstruction, the permission gate and permission modes control dispatch, and subagents already have separate execution limits. Leave checkout execution, sandboxing, playback and external effects there. Use a tool-free provider request for compilation. The worker dispatcher can drain durable work independently of interactive steps. Reuse the session database and notification path for job lifecycle events without advancing a user's revision from an unrelated worker. Keep old wiki and skill discovery, optional semantic cache, and existing offline evaluation intact.

1. Domain records and policies validate before publication. Ports isolate storage and input. Application services own retrieval, synthesis and memory. Infrastructure owns safe acquisition, job persistence and Markdown I/O. Only bootstrap chooses concrete implementations.
2. Store immutable source revisions and versioned Markdown generations beneath the existing project home. A single CURRENT switch commits pages and indexes together. This extra directory level allows recovery without replaying a partial rename sequence.
3. Approval covers a bounded manifest, provider and private destination. Revalidate at execution. Source failures keep previous good data. A successful subset is visibly incomplete. A cancelled job cannot commit. Require new approval for sharing, deletion and corrections. Existing stale pages remain readable in place.
4. Derived material can guide research. Its links must lead back to original evidence. Automatic memory is limited to redacted pointers and gaps. A generated answer never proves itself.

### Components
```mermaid
flowchart LR
  UI[CLI / TUI / HTTP] --> Harness --> KnowledgeManager
  KnowledgeManager --> ProgressiveRetriever --> Markdown
  KnowledgeManager --> Jobs --> Coordinator --> Extractor --> ChatModel
  Coordinator --> Synthesis --> Markdown
  Jobs --> Events --> Opik
```

### Ingestion
```mermaid
sequenceDiagram
  Operator->>Harness: Request import
  Harness->>Operator: Scope, provider and sources
  Operator->>Harness: Approve at revision
  Harness->>Jobs: Enqueue once
  Jobs->>Adapter: Recheck and normalize
  Adapter->>Extractor: New evidence
  Extractor->>Publisher: Validated receipts after barrier
  Publisher->>Repository: Validate, index and switch generation
  Publisher->>Jobs: Complete or incomplete
```

### Retrieval
```mermaid
sequenceDiagram
  Harness->>Manager: Question and project
  Manager->>Repository: Pin root and select categories
  Repository->>Manager: Descriptors
  Manager->>Repository: Relevant pages, neighbors, then excerpts
  Manager->>Harness: Budgeted evidence and citations
  Harness->>ChatModel: Marked untrusted context
```

### Continual learning
```mermaid
sequenceDiagram
  Harness->>Memory: Knowledge question and evidence IDs
  Memory->>Repository: Redacted pointer or gap
  Harness->>Operator: Propose reusable finding
  Operator->>Harness: Confirm or reject
  Harness->>Repository: Publish reviewed note on approval
```

### Worker synchronization
```mermaid
flowchart LR
  Manifest --> Pool
  Pool --> A[Acquire and extract A] --> Barrier
  Pool --> B[Acquire and extract B] --> Barrier
  Pool --> C[Failure receipt] --> Barrier
  Barrier --> Aggregate --> Promote --> Validate --> Commit
```

### Event integration
```mermaid
flowchart LR
  Tool --> SessionJournal --> Dispatcher
  Dispatcher --> JobEvents --> Inspection
  JobEvents --> Metrics --> Opik
  JobEvents --> Wake[Worker notification]
```

### Job lifecycle
```mermaid
stateDiagram-v2
  [*] --> proposed
  proposed --> queued: approved
  proposed --> rejected
  queued --> running
  running --> complete
  running --> incomplete
  running --> failed
  running --> cancelled
  queued --> cancelled
  running --> queued: interrupted
  incomplete --> proposed: retry failed
```

### Classes
```mermaid
classDiagram
  KnowledgeManager --> ProgressiveRetriever
  KnowledgeManager --> KnowledgeJobStore
  KnowledgeManager --> IngestionCoordinator
  IngestionCoordinator --> SourceAdapter
  IngestionCoordinator --> KnowledgeExtractor
  IngestionCoordinator --> KnowledgeRepository
  KnowledgeRepository <|.. MarkdownKnowledgeRepository
  KnowledgeRepository --> Page
  KnowledgeExtractor --> Extraction
  Extraction --> Claim
```

### Dependencies
```mermaid
flowchart TB
  Bootstrap --> Infrastructure --> Ports --> Domain
  Bootstrap --> Harness --> Application --> Ports
  Application --> Domain
  Presentation --> Harness
```

### Failure recovery
```mermaid
flowchart TD
  Restart --> Claim[Recover interrupted jobs]
  Claim --> Check{Already published?}
  Check -->|yes| Finish[Record receipt]
  Check -->|no| Resume[Reuse valid checkpoints]
  Resume --> Success{Any successful?}
  Success -->|yes| Commit[Commit valid subset]
  Success -->|no| Preserve[Keep last snapshot]
  Commit --> Finish
```
