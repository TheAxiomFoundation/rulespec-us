# rulespec-us agent notes

This repository holds the United States RuleSpec encodings in one directory per jurisdiction: `us/` for federal rules and `us-<code>/` for each state and the District of Columbia (for example `us-ca/`). `programs/` holds the declarative program specs that assemble those rules.

These rules cover the whole repository. Some state directories hold their own `CLAUDE.md`. Several of those still say to keep source slices under `sources/`. Follow this file there instead and add none. A stricter rule in a state's file still applies.

## Do

- Put RuleSpec encodings inside a jurisdiction directory, under `statutes/`, `regulations/`, `policies/` or `legislation/` (for example `us/statutes/7/2015/e.yaml` or `us-ca/regulations/mpp/63-300/1.yaml`), never at the repository root.
- Put tests beside each encoding as `.test.yaml`.
- For source material, keep only source registry or manifest metadata, when needed, and no source documents. The repository has no `sources/` directory, and the allow-list in `.axiom/repository-structure.yaml` does not permit one at the root.
- Encode primary source documents only, and encode each piece whole. The smallest piece that may be signed is one whole section of a statute or regulation, or one complete numbered page or section of an agency manual, with all of its parts. A single subsection, block or table of a longer section or page stays an unsigned draft until the rest is encoded. Call a manual, a set of regulations or an Act done only when all of it is encoded. This applies to new encodings. Parts of sections that are already here stay, and are completed over time.

## Do not

- Add singular rule roots, separate parameter/test fixture files, or generated formula artifacts.
- Put unrelated jurisdiction materials here, such as another country's rules. State law does belong here, in that state's directory. The directory sets the jurisdiction in each durable id: `us-ca/regulations/mpp/63-300/1.yaml` is `us-ca:regulations/mpp/63-300/1`.
- Add generated source payloads to Git.
