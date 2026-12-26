# Configuration (`factory.yaml`)

`eidos-factory` follows `warpdotdev/open-factory-spec` v0.1 (MIT) with Eidos- and factory-specific settings isolated cleanly under the standard `x-eidos` extension key.

The checked-in repository config lives at [`factory.yaml`](https://github.com/mchawa/eidos-factory/blob/main/factory.yaml):

```yaml
schemaVersion: "0.1"
name: eidos-factory

repositories:
  - owner: mchawa
    name: eidos-factory

workerDefaults:
  harness: goose
  runner: k8s-gvisor-small

secrets:
  - ANTHROPIC_API_KEY
  - OPENAI_API_KEY
  - GEMINI_API_KEY

networkPolicy:
  allowEgressHosts:
    - api.anthropic.com
    - api.openai.com
    - generativelanguage.googleapis.com

x-eidos:
  baseRef: origin/main
  strictDrift: true
  failOnWarnings: true
  specApproval:
    label: spec:approved
    command: /approve-spec
    statusContext: eidos/spec-approved
    hashSections:
      - mutations
      - expect
  protectedPaths:
    - "eidos/policies/**"
    - "eidos/eidos.yaml"
    - ".github/workflows/**"
    - ".github/actions/**"
    - ".github/CODEOWNERS"
    - "docs/CODEOWNERS"
    - ".gitlab-ci.yml"
    - ".gitlab-ci.yaml"
    - ".gitattributes"
    - "CODEOWNERS"
    - "factory.yaml"
    - "workers/**"
    - "runners/**"
    - "**/Dockerfile"
    - "**/Dockerfile.*"
    - ".dockerignore"
    - "deploy/**"
    - ".devcontainer/**"
  mergePolicy:
    mode: human              # human | direct_mode_auto | wave_auto (enable only after calibration)
    waveBatchSize: 15
    requireIndependentReview: true
  providers:
    anthropic:
      apiKeyEnv: ANTHROPIC_API_KEY
      maxConcurrentRuns: 40
      backoffMaxRetries: 5
    openai:
      apiKeyEnv: OPENAI_API_KEY
      maxConcurrentRuns: 60
      backoffMaxRetries: 5
    google:
      apiKeyEnv: GEMINI_API_KEY
      maxConcurrentRuns: 60
      backoffMaxRetries: 5
  runners:
    defaultTimeoutSeconds: 1800
    maxTurnsPerStage: 40
    prebakedImage: ghcr.io/mchawa/eidos-factory/worker:0.1
```

## Secret References

`secrets` and `x-eidos.providers.*.apiKeyEnv` list **environment variable names only**—never literal API keys. Validation rejects invalid or duplicate keys via `eidos-factory config validate`:

```bash
uv run eidos-factory config validate factory.yaml
uv run eidos-factory config show factory.yaml
```

## Worker Roles & Runner Specs

- Worker role prompts live alongside `factory.yaml` in [`workers/{triage,planner,builder,researcher,reviewer}/worker.md`](https://github.com/mchawa/eidos-factory/tree/main/workers).
- Runner specs live in [`runners/`](https://github.com/mchawa/eidos-factory/tree/main/runners). For example, [`runners/k8s-gvisor-small.yaml`](https://github.com/mchawa/eidos-factory/blob/main/runners/k8s-gvisor-small.yaml):

```yaml
platform:
  os: linux
  linux:
    dockerImage: ghcr.io/mchawa/eidos-factory/worker:0.1
    runtimeClass: gvisor
resources:
  cpu: "2"
  memory: 4Gi
  ephemeralStorage: 10Gi
security:
  runAsNonRoot: true
  allowForgeCredentials: false
```

For schema validation details, see [`packages/factory-core/src/eidos_factory/config/schema.py`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/eidos_factory/config/schema.py).
