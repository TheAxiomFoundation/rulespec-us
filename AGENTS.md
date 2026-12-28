# rulespec-us agent notes

This repository holds the United States RuleSpec encodings in one directory per jurisdiction: `us/` for federal rules and `us-<code>/` for each state and the District of Columbia (for example `us-ca/`). `programs/` holds the declarative program specs that assemble those rules.

These rules cover the whole repository. Some state directories hold their own `CLAUDE.md`. Several of those still say to keep source slices under `sources/`. Follow this file there instead and add none. A stricter rule in a state's file still applies.

## Do

- Put RuleSpec encodings inside a jurisdiction directory, under `statutes/`, `regulations/`, `policies/` or `legislation/` (for example `us/statutes/7/2015/e.yaml` or `us-ca/regulations/mpp/63-300/1.yaml`), never at the repository root.
- Put tests beside each encoding as `.test.yaml`.
- For source material, keep only source registry or manifest metadata, when needed, and no source documents. The repository has no `sources/` directory, and the allow-list in `.axiom/repository-structure.yaml` does not permit one at the root.
- Plan to encode a whole section of a statute or regulation, or a complete numbered page or section of an agency manual, including all its parts. Smaller pieces may be drafted separately but may not be signed on their own. For 7 CFR 273.1, 273.2, 273.7, 273.8, 273.9, 273.10, 273.11 and 273.24, land the list on main in rulespec-us before signing paragraphs separately and wait until the section and everything it reads are finished to close the list and call the section done. Until closure, programs for people may keep reading files they read on main today but cannot start reading a section file or anything that reads it, and programs in `.axiom/composer/tests-only/` marked `tests_only: true` may read finished files. Call a manual done only when all of it is encoded.

## Do not

- Add singular rule roots, separate parameter/test fixture files, or generated formula artifacts.
- Put unrelated jurisdiction materials here, such as another country's rules. State law does belong here, in that state's directory. The directory sets the jurisdiction in each durable id: `us-ca/regulations/mpp/63-300/1.yaml` is `us-ca:regulations/mpp/63-300/1`.
- Add generated source payloads to Git.
