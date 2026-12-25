# rulespec-us agent notes

This repository holds the United States RuleSpec encodings in one directory per jurisdiction: `us/` for federal rules and `us-<code>/` for each state and the District of Columbia (for example `us-ca/`). `programs/` holds the declarative program specs that assemble those rules.

These rules cover the whole repository. Some state directories hold their own `CLAUDE.md`. Several of those still say to keep source slices under `sources/`. Follow this file there instead and add none. A stricter rule in a state's file still applies.

## Do

- Put RuleSpec encodings inside a jurisdiction directory, under `statutes/`, `regulations/`, `policies/` or `legislation/` (for example `us/statutes/7/2015/e.yaml` or `us-ca/regulations/mpp/63-300/1.yaml`), never at the repository root.
- Put tests beside each encoding as `.test.yaml`.
- For source material, keep only source registry or manifest metadata, when needed, and no source documents. The repository has no `sources/` directory, and the allow-list in `.axiom/repository-structure.yaml` does not permit one at the root.

## How much of a source to encode

- **Primary sources only:** encode the law, the regulation or the agency document itself, never a summary of it.
- **Laws and regulations:** the unit is the section, or the numbered regulation. Encode it whole, with every part that states a rule. The rest of the Act isn't required.
- **Manuals, handbooks and other agency documents:** the smallest unit is one complete numbered page or section with all its parts. The document counts as encoded only when all its pages or sections are.
- **Drafts:** work may go part by part under a plan for the whole unit, but parts stay unsigned drafts until the unit is complete.
- **Reports:** name what is done, for example "page 1 of the manual". Never call a section, a manual or an Act encoded before it is.
- **Files that are here already:** a file that holds only part of a section stays, and the rest gets added over time.

## Do not

- Add singular rule roots, separate parameter/test fixture files, or generated formula artifacts.
- Put unrelated jurisdiction materials here, such as another country's rules. State law does belong here, in that state's directory. The directory sets the jurisdiction in each durable id: `us-ca/regulations/mpp/63-300/1.yaml` is `us-ca:regulations/mpp/63-300/1`.
- Add generated source payloads to Git.
