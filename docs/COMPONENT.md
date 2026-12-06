# Turnike as a GitLab CI/CD component

Status (2026-10-17, branch `feat/ci-component`): the component, its image recipe and the release jobs are in
the repository. No release tag exists, no image has been pushed, and the release jobs are not yet wired into
`.gitlab-ci.yml`. They are checked offline only (see "Validation").

| File | What |
|---|---|
| `templates/turnike.yml` | the component: `spec: inputs:` header, then `turnike-entry`, `turnike-exit`, `turnike-approve` (manual), `turnike-verify` |
| `component/turnike-component.sh` | the runner the jobs call (the component's counterpart of `ci/turnike-gate.sh`) |
| `component/Dockerfile` (+ `.dockerignore`) | the Turnike CLI image the jobs run in (python:3.12-slim, the gate, four dependencies) |
| `component/release.gitlab-ci.yml` | tag pipeline: build and push the image, create the catalog release |

## Use it

```yaml
include:
  - component: $CI_SERVER_FQDN/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase/turnike@1.0.0
```

With inputs:

```yaml
include:
  - component: $CI_SERVER_FQDN/<group>/<project>/turnike@1.0.0
    inputs:
      endpoint: https://turnike.example.com   # or a variable: $MY_TURNIKE_URL
      api_key_variable: TEAM_A_TURNIKE_KEY     # the NAME of the variable, never the key
      policy: .gitlab/turnike-policy.yml
      fail_mode: closed
```

Pin a released version. `~latest` follows new releases, including breaking ones. Including by branch or
commit SHA works with `gate_source: git` and a pinned `gate_revision` (finsight ran that way on 2026-10-19,
`turnike@<commit>`); without an image tag of its own, `gate_source: image` has nothing released to pull.

### Without the catalog: include by project path

Listing in the CI/CD Catalog needs the Maintainer or Owner role on this project, which the hackathon showcase
workspace does not grant its author (every member is a Developer). The template still works from any project when it
is included by path; the two placeholders the catalog would fill (`component.sha`, `component.version`) are then
not allowed there (the include fails with "unknown interpolation provided: version in component.version"), so the
template uses no `component.*` placeholder at all; pin the gate yourself:

```yaml
include:
  - project: gitlab-ai-hackathon/transcend-october-2026/43295543/showcase
    ref: main                      # or a commit
    file: templates/turnike.yml
    inputs:
      gate_source: git             # no CLI image has been released without the catalog
      gate_revision: <full commit id of the Turnike repository to run>   # e.g. the `ref` above, pinned
      entry_stage: .post
      exit_stage: .post
      verify_stage: .post
```

With `gate_source: git` the jobs run in `python:3.12-slim`, fetch the gate at `gate_revision` from `gate_repository`
and pip-install `requirements-gate.txt` (about a minute per job). Pin `gate_revision` to a commit you reviewed; the
default `main` follows the Turnike project. `gate_source: image` needs a released image (`image_tag`, default `latest`).

### The Duo flow in another project

The CI jobs above gate any project. The "Turnike Supervisor" flow (proposer, executor, the flow's own gate steps) is a
catalog agent of the hackathon group; a project in that group enables it under Automate > Agents. Its gate steps need
the Turnike gate code in `/tmp/turnike-trusted`, which `.gitlab/duo/agent-config.yml` sets up before the sandbox is
applied. In the Turnike repository that file extracts the code from the project's own default branch; another project
has no such code, so it uses `component/agent-config.foreign.yml`: copy it to the project's default branch as
`.gitlab/duo/agent-config.yml`. It downloads the gate files of exactly one pinned Turnike commit through the repository
archive API (one archive per path, each checked to be cut from that commit before extraction; git over HTTPS to another
project has no credentials inside the flow sandbox), checks that the extracted files' content digest is the one recorded
in the file (the archive's name says which commit GitLab claims to have cut, not what the bytes are), then builds the
same venv as the Turnike project's own file; moving the pin is a reviewed change to that file, written together with
its digest by `python scripts/foreign_pin.py update <commit>` and checked by `tests/test_foreign_agent_config.py`. The project also needs `turnike-policy.yml` on its default
branch (the policy is read from the MR's target branch) and the three CI/CD variables below.

### Prerequisites: the include line alone is not enough

1. **Merge request pipelines that run your tests.** The jobs run only in merge request pipelines
   (`merge_request_event`), as in this project. The project needs MR pipelines that also run its tests and,
   if the gate should read them, the scanners (`AST_ENABLE_MR_PIPELINES: "true"` for GitLab's SAST, secret
   and dependency templates). This project's `workflow:` rules in `.gitlab-ci.yml` are an example. Without
   them, the MR pipeline would contain only the gate job in `.post`, and **GitLab does not create a
   pipeline whose only jobs are in `.pre` or `.post`**, so the gate does not run at all.
2. **A policy** on every branch that MRs target, at the `policy` path. The gate reads it from the MR's
   target branch only, so an MR cannot loosen its own gate. No policy there means every decision fails
   closed. This includes the onboarding MR itself: until it is merged, its own entry gate reports
   "gate unavailable" and holds, by design; a person reviews and merges it, the next MRs are gated. Start from the release's copy, which is `turnike-policy.yml` at the tag, or
   `docker run --rm <image>:<version> cat /opt/turnike/turnike-policy.yml`. Review `flow_accounts` (the
   Turnike project's flow service account) and the `blast_radius` globs for your repository, then check the
   file with `python -m gate policy-lint --strict --policy <path>` (also available inside the image).
3. **CI/CD variables** (Settings > CI/CD > Variables), masked and hidden:

   | Variable (default name) | Value |
   |---|---|
   | `TURNIKE_ENDPOINT` | model server URL (self-hosted GPU server, Docker/RunPod/Modal deployment, or local tunnel), read through the `endpoint` input |
   | `TURNIKE_API_KEY` | the key the server operator issued. `TURNIKE_API_KEYS` on the server gives each consumer its own key and rate budget. |
   | `TURNIKE_GITLAB_TOKEN` | token of a bot user with the **Reporter** role and scope `api`. It reads the MR and posts the Turnike Receipt. Use **Developer** only when the policy sets `verify.on_block: revert`, and never Maintainer. Project access tokens need Premium on GitLab.com. |

   Anyone who can push a branch can edit `.gitlab-ci.yml` there and read unprotected variables in that
   pipeline. The Turnike project accepts this today: its variables are masked and unprotected
   (`INTEGRATION.md` §5). The hardened setup is in `INTEGRATION.md` ("Security review 2026-10-15", H2):
   a Reporter-only bot, protected variables, and the gate jobs run from a pipeline execution policy, so MR
   branches can neither remove nor edit them. Protected variables reach only pipelines on protected refs.
   Check how your MR pipelines get them before switching.

The default stage `.post` always exists and runs after every other stage, `deploy` included. The gate
therefore sees the finished test and scanner jobs, and also runs after any review-app deploys. A custom
stage also works if it comes after the tests and the scanners and is listed in `stages:`. Pending jobs in a
later stage make the in-pipeline status read `running`, because `gate/gitlab_evidence.py` skips only the
`gate`, `deploy` and `.post` stages.

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `endpoint` | `$TURNIKE_ENDPOINT` | model server URL, or a variable reference. If unset, the gate fails closed (ESCALATE record, exit 30) |
| `api_key_variable` | `TURNIKE_API_KEY` | **name** of the variable that holds the API key (`^[A-Za-z_][A-Za-z0-9_]*$`) |
| `gitlab_token_variable` | `TURNIKE_GITLAB_TOKEN` | **name** of the variable that holds the GitLab token. If unset or empty, only `CI_JOB_TOKEN` is used: the runner unsets `GITLAB_TOKEN` and `GITLAB_OAUTH_TOKEN`, which the gate would otherwise fall back to. Most MR endpoints refuse the job token, so the gate fails closed and posts no receipt |
| `policy` | `turnike-policy.yml` | policy path, read from the target branch |
| `entry_stage`, `exit_stage`, `verify_stage` | `.post` | stage of each job. `turnike-approve` runs in `exit_stage`, next to the `turnike-exit` job it needs |
| `approval_environment` | `turnike-approval` | environment of the manual `turnike-approve` job. Protect it so only maintainers can run the job (see "Approving a held step") |
| `fail_mode` | `open` | `open`: exit 30 (gate unavailable) does not fail the pipeline, as in the Turnike project's own jobs. `closed`: it does. In both modes the record fails closed, ESCALATE (10) never fails the pipeline and BLOCK (20) always does |
| `image` | `registry.gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase/turnike-gate` | image repository; the tag is always the component version |
| `gate_source` | `image` | `image`, or `git` for the fallback described below |
| `gate_repository` | `https://gitlab.com/gitlab-ai-hackathon/transcend-october-2026/43295543/showcase.git` | used only with `gate_source: git` |
| `gate_revision` | `main` | revision of the Turnike repository for `gate_source: git`; pin a full commit id |
| `image_tag` | `latest` | tag of the CLI image for `gate_source: image`; pin a version |
| `flow_account` | username of the Duo flow's service account; only its `turnike: proposal` / `turnike: fix` commits skip `turnike-entry` | this project's flow account |

Two more variables take effect when the project defines them:

- `TURNIKE_WARMUP_SECONDS`: the runner polls `/health` for this long before deciding (default 600).
- `TURNIKE_FLOW_ACCOUNTS`: the gate unions it with the policy's `flow_accounts`. Unlike this project's own
  jobs, the component does not set it.

## What the jobs run

The four jobs have the same names, rules, `needs`, environment, artifacts and exit codes as the jobs in this
project's `.gitlab-ci.yml`, and `tests/test_component_template.py` compares them. `fail_mode` applies to
the three deciding jobs; `turnike-approve` is manual and exits 0 (approved) or 1 (refused) under the rule's
`allow_failure: true`, as in this project.

**Do not rename the jobs.** Several readers find the records by job name: the Duo flow
(`gate/flow_gate.py`), the verify stage (`gate/verify_collect.py`), the approval re-check
(`gate/approval_check.py`) and `scripts/collect_decisions.py`. For the same reason, a project that defines its
own `turnike-*` jobs must not also include the component, because GitLab would merge the two definitions.
This project is one of those.

### Approving a held step (`turnike-approve`, `turnike-approve-entry`)

An exit ESCALATE ("Held for a person.") can be released by a person, as `INTEGRATION.md` "Approve loop"
describes for this project; since 2026-10-19 an entry ESCALATE ("Held before the agent ran.") can be too:
`turnike-approve-entry` is a manual job on every MR pipeline (`needs: turnike-entry`, same environment), its
approval binds to that pipeline's entry record, the flow's entry step reads it when the flow is mentioned
again, and `turnike-exit` does not judge the approved text a second time (`INTEGRATION.md`, "Approving a held entry").

One-time setup:
1. Protect the `approval_environment` (Settings > CI/CD > Protected environments, "Allowed to deploy":
   Maintainers; Premium/Ultimate).
2. Set `approve.min_access_level` (default 40, Maintainer) and `approve.flow_wait_s` in the policy on the
   target branch. They stay policy keys, not inputs, so an MR's own CI configuration cannot lower them.
3. Make the GitLab token able to read project members, or every approval is refused.

To approve, a maintainer opens the pipeline of the flow's `turnike: proposal for the exit gate` commit and
presses **play** on `turnike-approve`. The job:
- reads that pipeline's `turnike-exit` artifacts (`needs`) and the current target policy;
- records who pressed play (`GITLAB_USER_LOGIN` / `GITLAB_USER_ID`) in
  `decisions/approve-<iid>-<pipeline>.json`;
- posts the approval receipt `A<nnnn>`.

`turnike-verify` later re-checks the person and the binding through the API.

`component/turnike-component.sh` makes the same gate calls, in the same order and with the same flags per
call, as `ci/turnike-gate.sh`, and writes the same files. It differs as follows (where `ci/turnike-gate.sh` has
since caught up, the point says so):

- **Gate code.** It comes from `TURNIKE_HOME` (`/opt/turnike`): either the image, or the git fetch at the
  component's commit. It never comes from the MR or its target branch. The trusted directory is first on
  `sys.path`, and `python -I` keeps the checkout off `sys.path` altogether. So neither a `gate/` package
  nor a `json.py`, `yaml.py` or `httpx.py` committed by the MR is imported. Both are tested.
- **Policy.** It comes from the target branch at the `policy` path. The branch is fetched by full ref name
  (`refs/heads/<target>`) into a fresh repository, and nothing is read unless that fetch succeeded. This
  rules out a tag named like the branch, config or hooks planted in the checkout's `.git`, and a stale
  `FETCH_HEAD` that still names the MR. Since 2026-10-17 `ci/turnike-gate.sh` fetches its policy and its gate
  code the same way and fails closed when the fetch fails (`INTEGRATION.md`, "Trust model").
- **Secrets by name, and only by name.** The key and the token are read from the named variables with
  `printenv` (no `eval`) and are never printed. The runner then unsets `GITLAB_TOKEN`,
  `GITLAB_OAUTH_TOKEN`, `GITLAB_BASE_URL`, `DUO_WORKFLOW_GIT_HTTP_BASE_URL` and `TURNIKE_ENDPOINT`. This
  way a project variable with one of those names cannot choose the token, the GitLab host or (in
  `verify`) the server.
- **Clean outputs.** `decisions/` and `turnike/` are emptied first, so files the MR commits there are not
  shipped as gate artifacts. `approve` keeps them because they hold the `turnike-exit` artifacts it binds
  to, and it refuses the approval when either directory is a symlink. `ci/turnike-gate.sh` does the same.
- **No symlinked proposal.** If `turnike-flow/proposal.json` is a symlink, the runner deletes it and the
  exit gate fails closed. The proposal is copied into `turnike/exit-proposal.json`, an artifact, so a link to
  `/proc/self/environ` would otherwise copy the job's environment there, secrets included.
  `ci/turnike-gate.sh` does the same.
- **`inherit: default`** keeps only `tags`, `timeout`, `retry` and `interruptible` from the project's
  `default:`. A default `before_script`, `after_script`, `services` or `cache` would otherwise run in the
  Turnike image, or restore files into the checkout the gate reads.

### How the jobs get the gate code

- **Image (default).** `component/Dockerfile` builds python:3.12-slim with:
  - git;
  - `requirements-gate.txt` (pydantic, pyyaml, httpx, jinja2);
  - the files `ci/turnike-gate.sh` extracts: `gate/`, `server/__init__.py`, `server/settings.py`,
    `report/__init__.py` and `report/sci.py`;
  - the runner and the release's policy.

  `component/Dockerfile.dockerignore` limits the build context to those files. This is a separate image
  because `server/Dockerfile` is the CUDA/PyTorch model server: several GB that a gate job never uses.

  The image runs as root because GitLab mounts the checkout owned by the runner's user, and the job writes
  its artifacts there. The release pipeline tags the image with the component version, and the component
  pulls `<image>:$[[ component.version ]]`.
- **git (the documented fallback)**, for runners that cannot pull from this registry. `gate_source: git`
  runs in `python:3.12-slim`, installs git, fetches `gate_repository` at `$[[ component.sha ]]` (the
  template's exact commit) and runs `pip install -r requirements-gate.txt`.
  - It needs network access to the repository and to PyPI, and adds about a minute.
  - It is not `pip install git+<url>`. The repository has no `pyproject.toml`, and packaging it would put
    the top-level packages `gate`, `server` and `report` into site-packages.
  - For a private Turnike project, set
    `gate_repository: https://gitlab-ci-token:${CI_JOB_TOKEN}@gitlab.com/<path>.git` and add the consumer
    project to the Turnike project's job token allowlist. That allowlist also covers image pulls from a
    private registry.

## Publishing to the CI/CD Catalog (owner, on GitLab)

1. Give the project a description. The catalog also needs the root `README.md`, which exists, and at
   least one `templates/` component at the tagged commit.
2. Under Settings > General > Visibility, project features, permissions, turn on **CI/CD Catalog
   project**. This needs the Maintainer or Owner role. The GraphQL mutation `catalogResourcesCreate` does
   the same.
3. Make sure the container registry is enabled and consumers can read it. For a public project it is.
4. Wire in the release jobs. **Append** to the lists that already exist in the root `.gitlab-ci.yml`; do
   not add a second `include:` or `workflow:` key, because YAML keeps only the last one:
   - add `- local: component/release.gitlab-ci.yml` to `include:`;
   - add `- if: $CI_COMMIT_TAG` to `workflow: rules:`. Today's rules start only MR and branch pipelines,
     so tags get no pipeline.

   This branch leaves `.gitlab-ci.yml` unchanged because another change owns that file.
5. Protect the release tags (Settings > Repository > Protected tags). `<image>:<version>` is a mutable
   registry tag, so if your GitLab has protected or immutable container tags, protect those too.
6. Tag a semantic version **without a `v`** (`1.0.0`) and push the tag. `1.0.0-rc.1` is a pre-release,
   which `~latest` skips. The tag pipeline then runs:
   1. the tests;
   2. `turnike-component-image`, which pushes `$CI_REGISTRY_IMAGE/turnike-gate:1.0.0`;
   3. `turnike-component-release`, which creates the release.

   The catalog takes only releases created by the `release` keyword in a CI/CD job, not ones made through
   the Releases API or the UI.
7. Check that the catalog lists `turnike`. Then open an MR in a separate sandbox project that includes
   `turnike@1.0.0`. This project cannot include its own component (see the job names above).

## Validation

**Offline, in this repository:**

- `tests/test_component_template.py` checks:
  - the header and the body;
  - that every `$[[ inputs.x ]]` matches a declared input, and that every input is used;
  - the defaults against their own regex and options;
  - every `gate_source` x `fail_mode` combination, resolved through `extends` (image, script, stage,
    exit codes, `inherit`);
  - that rules, `needs`, environment and artifacts match `.gitlab-ci.yml`;
  - that `turnike-approve` is manual with `allow_failure: true`, needs the `turnike-exit` artifacts in the
    same stage, and takes its environment from the input;
  - that each gate call has the same order and flags as in `ci/turnike-gate.sh`;
  - the Dockerfile's file list against that script's `git archive`, and against the `.dockerignore`;
  - the release jobs.
- `tests/test_component_runner.py` runs the runner against a local git origin.
  - With a fake gate, it checks: the calls and flags, secrets by name, the fallback variables, the
    target-branch policy, a tag named like the branch, planted `.git` hooks and config, that MR modules
    are never imported, an unfetchable target, and a symlinked proposal. For `approve`, it checks that the
    exit artifacts are kept, the approver flags, `--no-post` without a token, and that a symlinked
    `decisions/` is refused.
  - With the real gate, assembled like the image, it checks that the gate fails closed (exit 30 and an
    ESCALATE record) when GitLab is unreachable, and that `approve` without an exit record is refused
    (exit 1 and a refused approval record).
  - Mutating the runner (no `-I`, the old fetch, no `unset`, no symlink check, no cleanup, an echoed
    key) fails these tests.
  - These tests skip where git is missing. That includes this project's own `test` job, whose image has
    no git; adding git there would also run them under Debian's `dash`.

**Not done:**

- GitLab's CI Lint on a consumer pipeline (there is no GitLab offline).
- `docker build` (there was no Docker daemon on the build machine).
- A run under `dash` (the local `/bin/sh` is bash).
- A real release.

On the first release, check that `$[[ component.version ]]` and `$[[ component.sha ]]` resolve as
documented, and that GitLab serves the fetch by commit SHA that the git fallback uses.

## Limits

- **The MR's own CI configuration decides whether the gate runs.** An MR can drop the include. (Until 18 Oct it
  could also title its head commit `turnike: ...` to skip the entry job; the exemption now needs the flow account
  named by `flow_account` and one of its two gated titles.) This holds for this project's own jobs too.
  - For a merge gate, the commit title is no stronger than editing `.gitlab-ci.yml`, but it is harder to
    spot in review.
  - The Duo flow fails closed without an entry record.
  - To make the gate mandatory, run the component from a pipeline execution policy.
  - Tying the exemption to the flow account's login (`$GITLAB_USER_LOGIN`) is an open decision for the
    owner.
- **Scanner reports from the checkout.** With `--artifacts-dir .`, the gate reads `gl-*-report.json` from
  the checkout when it cannot get the scanner jobs' artifacts through the API. An MR can commit such a
  file. This project's jobs behave the same way; the fix belongs in `gate/gitlab_security.py`.
- **Artifact readers.** The records and contexts hold MR text, notes and linked issues as the token can
  read them, including internal notes and confidential issues. Anyone who can read the job artifacts can
  read them, and on a public project that is everyone.
  - A consumer can redefine `artifacts: access: developer` per job in its own `.gitlab-ci.yml`, because
    GitLab merges jobs with the same name.
  - The Duo flow then cannot read the records anonymously, and `verify` needs a token with at least
    Developer.
- **Supply chain.** Nothing is pinned by digest: neither the base images (`python:3.12-slim`, `docker:27`,
  `gitlab-org/cli:latest`) nor the image the component pulls, which is a version tag.
  `requirements-gate.txt` pins versions but has no hashes.
- **Failures before the gate starts.** If the image pull or the git-mode fetch fails, the job errors
  without writing a record, and that fails the pipeline in both fail modes.
- **Fixed paths and names.** The job names, the artifact paths (`decisions/`, `turnike/`) and the proposal
  path (`turnike-flow/proposal.json`) are fixed.
- **Variable precedence.** The inputs reach the jobs as job variables: `TURNIKE_HOME`,
  `TURNIKE_COMPONENT_ENDPOINT`, `TURNIKE_POLICY_PATH`, `TURNIKE_API_KEY_VARIABLE`,
  `TURNIKE_GITLAB_TOKEN_VARIABLE`, and in git mode `TURNIKE_GATE_REPOSITORY` and `TURNIKE_GATE_REVISION`.
  Under GitLab's variable precedence, a project or group variable with one of these names overrides the
  input, so do not define them there.
- **Duplicated logic.** The runner repeats the logic of `ci/turnike-gate.sh`. The tests catch drift in the
  calls, their flags and the output paths, but not in the logic between them.
