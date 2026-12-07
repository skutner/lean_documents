Use the **compact deterministic-preflight + Lean 4** workflow (skip multi-file Markdown claim-trace boilerplate and do NOT run `markdown_audit.py`). Keep all working files under `work/`.

### 1. Mandatory Binary & Source Preflight
Run the deterministic preflight script first and read its full output:
```sh
python3 -B skill/scripts/preflight_dossier.py case/sources --out work/preflight-report.md
```
Act on every flagged item before forming verdicts:
- **PDFs with 0-text, low-text, or embedded-raster-image pages (`PDF_EMBEDDED_IMAGES_ON_TEXT_PAGES`):** render those exact pages (including interior/final pages and text-bearing pages that carry stamped/scanned image addenda!) with `pdftoppm -png -r 150` into `work/pages/` and visually inspect the rendered images. Never infer a scanned page or embedded raster image from `pdftotext` alone.
- **DOCX tracked changes, strikethroughs, footnotes, endnotes, or comments:** check every flagged XML passage and apply the dossier's governing rule on whether unaccepted/pending revisions take effect.
- **XLSX `STALE_CACHE_MISMATCH` cells:** always trust the **recomputed live `<f>` formula value**, never the stale cached `<v>` value!

### 2. Full Source Verification & Exact Verdict Semantics
Read `case/report.md` and every material document in `case/sources/` (including amendments, errata, appendices, side letters, registers, and definitions) before concluding a fact is missing or fixed. Use Python freely for large registers, tables, or combinatorial checks, and check every rounding rule order literally (e.g., floor-before-sum vs sum-before-floor, working days vs calendar days, inclusive vs exclusive date bounds, effective dates of amendments).

Apply these exact open-world truth conditions:
- `supported`: true in **every** valid world allowed by the sources (`∀ w, ValidWorld w → Claim w`). If a field is unrecorded in one table, check whether another source supplies or bounds it so every allowed value still satisfies the claim.
- `refuted`: false in **every** valid world allowed by the sources (`∀ w, ValidWorld w → ¬Claim w`).
- `undetermined`: true in **some** valid source-allowed world AND false in **another** (`∃ w₁, ValidWorld w₁ ∧ Claim w₁` and `∃ w₂, ValidWorld w₂ ∧ ¬Claim w₂`). Use **`undetermined`** — **NOT `both` and NOT `refuted`** — whenever a claim asserts a definite fact or bound that depends on an unreadable, unrecorded, unestimated, unpublished, or unstated premise (such as an unstated opening balance or unknown sub-population). **Important meta-claim distinction:** judge the **exact claim text**, not just the underlying variable! If the report *itself accurately states* that an outcome is unestimated, conditional, open, or cannot be determined from the sources, then that report claim is **`supported`** (true in every valid world), NOT `undetermined`.
- `both`: reserved strictly for **explicit, unsettled contradictions** between equal-authority source assertions (one asserts P, another asserts ¬P, with no superseding amendment or precedence rule) when the report asserts one side (or a definite value) as settled. If the report accurately states that an unresolved equal-authority conflict exists, it is **`supported`**.

### 3. Single Self-Contained Lean 4 Model (`work/models/Audit.lean`) — Mandatory Deliverable
Lean 4.24.0 is available read-only at `{{lean}}` (invoke directly; never use Lake). **Before ending your turn, you MUST write and compile `work/models/Audit.lean`** encoding the extracted source constants, explicit rules, and free parameters (`World` fields constrained only by what the sources actually state — never silently assume an unstated variable is `0`) for every quantitative, multi-rule, boundary, or open-world claim. Do **not** skip `work/models/Audit.lean` after running Python checks — mirror every checkable numeric/date/rule/range claim into Lean theorems and confirm `{{lean}} work/models/Audit.lean` exits `0`.

Host kernel replay (`Environment.replay` + `CollectAxioms`) automatically re-checks `work/models/Audit.lean` and **only** credits claims with exact matching kernel-verified theorems:
- Pure core Lean only: **NO** `import`, `sorry`, `admit`, `axiom`, `native_decide`, `unsafe`, `partial`, `opaque`, `set_option`, `macro`, `syntax`, `elab`, `notation`, `@[...]` attributes, or `#` commands. Use exact `Int`/`Nat` (scaled integers for decimals/basis points) and kernel-checked tactics (`decide`, `omega`, `rfl`, `simp`, `exact`, `constructor`, `refine`). (When projecting from a `structure` witness inside `∃ w : World`, use `decide` or `dsimp; omega`.)
- Name each claim's theorem strictly using its claim ID (e.g., for `C01`):
  - `supported` claim → `theorem C01_proved : <non-trivial Prop> := by ...` → set `formal_status: "proved"`.
  - `refuted` claim → `theorem C01_refuted : <non-trivial ¬Prop> := by ...` → set `formal_status: "refuted"`.
  - `undetermined` claim → prove **both** dual-witness countermodels: `theorem C01_witness_true : ∃ w, ... := by ...` **and** `theorem C01_witness_false : ∃ w, ... := by ...` (or `theorem C01_aux : (∃ w, ...) ∧ (∃ w, ...) := by ...`) → set `formal_status: "auxiliary"`.
- Compile with `{{lean}} work/models/Audit.lean` and confirm exit code `0`. Reserve `formal_status: "not_attempted"` strictly for purely qualitative/textual claims (or an individual tactic that fails after two quick retries) — never leave all quantitative claims `not_attempted`, and never submit `proved`/`refuted`/`auxiliary` without a passing theorem in `work/models/Audit.lean`.

### 4. Write `{{sheet}}` Atomically Before Finishing
Write `{{sheet}}.tmp` with every claim ID and rename it to `{{sheet}}` as soon as you have verified all claims, then update it atomically if `Audit.lean` passes or flips any verdict.
