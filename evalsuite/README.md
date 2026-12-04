# Evaluation suite

This folder holds the tools that decide whether an audit run counts as evidence that Evidence-to-Proof Review works. It is separate from `validation/`, which records the audits that were executed.

| Part | File | What it does |
| --- | --- | --- |
| Scorer | `scorecard.py` | Scores finished audits against answer keys, with baselines and a gate. |
| Blindness | `blindness.py` | Keeps answer keys away from the audited agent and looks for leaks afterwards. |
| Case generator | `generate.py` | Writes cases whose answer keys are computed by a program. |
| Blind runner | `run_blind.py` | Runs each contestant on staged cases through ALA, with only the case mounted. |
| Comparison | `compare.py` | Compares two contestants on the same claims. |

None of these calls a model except `run_blind.py run`. The first live blind campaign is summarized under [What has been run](#what-has-been-run). The generator, runner and comparison tools also have stand-in tests. What is still missing is listed under [Not built yet](#not-built-yet).

## What the scorer adds

`validation/evaluate.py` compares one field, `semantic_state`, with the answer keys and reports the number of matches. `scorecard.py` keeps that comparison, claim for claim, and adds the context needed to read it.

- **Baselines.** What a constant answer scores on the same claims. A report with no injected problem expects `supported` everywhere, so agreement on it shows the absence of false alarms and nothing else. The scorer therefore reports reports with and without injected problems separately.
- **Error directions.** `false_support` (a claim that should not be accepted is marked supported), `false_refutation`, `error_detection` and `withheld_support`, each with a 95% Wilson interval.
- **Echo.** Where a key row carries `echo_state`, the verdict of a reader who believes what the packet says about itself, the scorer counts the answers that give that verdict, separately for definite verdicts and for `undetermined`, with a control for each. A claim counts when any repeat gives the verdict. Keys without the field have no such claims, and the rates are then empty. See [What the packet says about itself](#what-the-packet-says-about-itself).
- **False formal certainty.** Claims whose verdict disagrees with the key although a finding carries `proved` or `refuted`. This is the failure the product must not have, because a checked theorem then stands behind a wrong answer.
- **Evidence.** Recall of the source anchors the key lists, after resolving extraction anchors such as `docx-p-0006` to the visible markers such as `[P02]` that label them. Brief and report anchors in a key are dropped, because the audit contract does not accept them as source evidence.
- **Repeats.** A claim audited several times keeps one record. It counts as correct only when every repeat is correct, and as a false support when any repeat says supported. Runs whose findings are byte-identical count as one audit, and a report with no run counts as zero.
- **Coverage.** Reports with no run, listed runs that produced no findings, claims without a finding, findings without a key, and duplicated runs are all listed and all fail the coverage check.
- **Blindness.** Whether the answer keys and the run labels were readable from the folders declared as visible to the audited agent, and whether key wording shows up in the run.
- **Gate.** Thresholds read from a file written before the runs. The exit status is 1 unless every check passes. A threshold name the gate does not know, or a value of the wrong type, stops the scorer, so a misspelling cannot drop a check.

The argument audit (`argument_status`) is not scored, because the current keys carry no expected value for it.

## Score the retained runs

```sh
python3 evalsuite/scorecard.py --keys examples/evaluator --agent-root . \
  --gate evalsuite/thresholds.json --output tmp/evalsuite/scorecard-legacy.json
```

`--agent-root .` states that the audited agents could read the whole repository, which is how the retained runs were made. The command exits with status 1: agreement is complete, but the gate refuses to treat it as proof. The reasons are in the `gate` section of the output.

Reading on the twenty retained runs, 10 November 2026:

| Measure | Result |
| --- | --- |
| Agreement, all claims | 237 of 237 |
| Best constant answer, all claims | 60.8% (always `supported`) |
| Agreement, reports with injected problems | 124 of 124, against 46.0% for the best constant answer |
| Agreement, reports without injected problems | 113 of 113, against 100% for always `supported` |
| Injected errors detected | 62 of 62, interval 94.2% to 100% |
| False support | 0 of 93, interval 0% to 4.0% |
| False refutation | 0 of 144, interval 0% to 2.6% |
| False formal certainty | 0 |
| Expected source anchors cited | 617 of 619 |
| Blindness | exposed: the keys lie inside the declared agent root |
| Repeats per report | 1 |
| Runs with key wording in authored files | 3 |

The three flagged runs share eight or nine consecutive words with a key rationale, wording that appears nowhere in the supplied report or sources. Each needs a human reading; the scorer lists the phrases under `per_run[].contamination`. Shared wording can come from reading the key, from one model family writing both texts, or from chance.

## Blindness

The audited agent must not be able to read the answer keys, the other report variant, authoring masters or earlier audits of the same report. An instruction in a prompt is not a boundary. `blindness.py` treats the boundary as data.

- `exposure` reports whether a protected path lies inside, or contains, a folder declared as readable by the agent. Paths are compared after resolving symbolic links and then by file identity, so the same folder written in another letter case still counts. A declared root that is not an existing directory gives `not_attested`.
- `seal` copies answer keys to a new folder outside every declared agent root and embeds one canary string in all of them.
- `stage` copies one report and its sources into a new folder named `run-<random>`. The report is always `case/report.md`, so neither the folder nor the report file name reveals the dossier or the variant. The label goes to a records folder outside the arena, together with the hashes of the staged files. Each staging of the same report gets the next audit number unless `--repeat` names one, and a number already used is refused. Staging refuses symbolic links, a records folder inside the arena, a withheld path that does not exist, and any staged file, including the copied skill, that holds a canary or the bytes of withheld material.
- `scan_run`, used by the scorer, searches every file of a finished run for the canary, and every text file for eight consecutive words of a key rationale that appear in agent-authored files and nowhere in the supplied inputs. With the stage record, a file counts as supplied only when its hash was staged. Without it the scan goes by folder names, which an agent could imitate, so the gate accepts only scans made against stage records.

```sh
mkdir -p /arena
python3 evalsuite/blindness.py seal --source /keys/draft --dest /keys/sealed --agent-root /arena
python3 evalsuite/blindness.py stage --report fixture/report.md --sources fixture/sources \
  --arena /arena --records /keys/records --dossier 11-example --variant mixed \
  --withheld /keys/sealed --withheld fixture/report-correct.md --skill skills/evidence-to-proof-review
python3 evalsuite/scorecard.py --runs /exported-bundles --keys /keys/sealed \
  --records /keys/records --agent-root /arena --gate evalsuite/thresholds.json --output scorecard.json
```

The exported bundle of each run must sit in a folder named after its `run-<random>` id, so the scorer can match it with its stage record.

Limits that the tool cannot remove:

- The agent roots are declared by whoever runs the scorer. The tool does not observe what a sandbox mounted. The status is therefore `isolated_as_attested`, never "verified".
- Folders are compared by location. A hard link to a key file placed inside an agent root is not detected.
- File names under `sources` are staged unchanged. A fixture must not name a source after the variant.
- The pilot launcher mounts the whole repository read-only for the agent (`tools/ala.mjs`). A run made that way is exposed to anything stored in the repository, including `examples/evaluator/` and `validation/runs/`. A blind run goes through `run_blind.py`, which mounts only the staged folder, a private home and the Lean toolchain. Pilot runs also share the agent's state (session history) with earlier runs and with your own sessions, so a pilot run is not blind against them.
- A clean scan shows that no key wording was copied. It does not show that the keys were never read.
- Runs that were audited with the keys readable cannot be made blind afterwards.

## Cases with computed answer keys

The retained answer keys are opinions of the fixture authors, written together with the errors. `generate.py` builds cases where no opinion is involved.

A case starts as structured facts. Some facts are deliberately left out of the rendered sources and become unknowns with a finite set of possible values: an approval sheet that is not in the packet, a reply date that was not recorded, an illegible signature. A claim is a statement that is true or false once every unknown has a value. Its verdict is computed by trying every combination the sources allow:

| The claim is | Verdict |
| --- | --- |
| true in every combination | `supported` |
| false in every combination | `refuted` |
| true in some and false in others | `undetermined` |

The correct report holds only supported claims. The mixed report replaces some of them with typed errors, such as a total that uses a superseded amount, a deadline computed under the wrong rule version, or a statement about a document that was not supplied. The same computation decides what each error deserves, and a replacement that happens to stay true is dropped.

```sh
python3 evalsuite/generate.py --fixtures /campaign/fixtures --keys /campaign/keys-draft --seed 7 --dossiers 30
```

Four case families exist: a sampled payment ledger (sums, counts, bounds), reply deadlines under two rule versions (dates, rule choice, extensions), an approval policy (rule entailment) and a calibration packet with a transmittal sheet (what the packet says it holds against what it holds). Each key row carries the claim kind, the error type and the derivation: how many combinations were tried, in how many the claim is true, and the range of values the sources allow.

Two harder families, `casework` and `procurement`, and ten families with a named flawed reader live in modules of their own. They are described under [Two harder families](#two-harder-families) and [The ten families with a named flawed reader](#the-ten-families-with-a-named-flawed-reader).

A dossier many times as large is made with [`--scale N`](#larger-dossiers---scale-n), for six of the families.

Nothing but the sources tells a right claim from a wrong one:

- Both reports of a dossier use the same claim identifiers in the same order.
- Every wording occurs both as a right claim and as a wrong or unestablished one. An exact count is right when the sources settle it and unestablished when a sheet is missing. A claim about the rule version or the approval tier is made about a case on either side of the boundary. A statement about an annex is right or wrong depending on whether the annex was supplied and what it says. A test fails if any wording, alone or with its citations, is one-sided over several hundred cases.
- Gaps are not always present. A missing approval sheet, an unrecorded reply, an undecided extension and an illegible signature are each absent from four or five cases in ten, so no gap can be assumed.

The tests derive every verdict a second time, with separately written code that reads only the rendered Markdown. On 80 generated cases, twenty of each family, the two derivations agree on every claim.

### Larger dossiers: `--scale N`

```sh
python3 evalsuite/generate.py --fixtures /campaign/fixtures-x12 --keys /campaign/keys-draft-x12 --seed 7 --dossiers 6 \
  --families ledger,approvals,tables,conflict,earlier,defaults --scale 12
```

`--scale N` (an integer of 1 or more, default 1, one value per run) makes every dossier N times as large, in single merged source documents, so that a campaign can find the size at which a reviewer's accuracy falls. A scale-N dossier is **N blocks**. Each block is drawn by the family's own scale-1 recipe, with the same distributions, the same share of trap claims, the same controls and the same error names. Its entities carry names that no other block has, so a claim is judged over the open facts of its own block alone and the key stays computed. The rows and sections of the blocks are interleaved in the merged documents, so that no block is contiguous, and the claims of all blocks are shuffled together. A report then holds N times as many claims as at scale 1, numbered `C001…` in one sequence (the number has two digits up to 99 claims and as many as it needs beyond that), and both reports use the same order.

Six families support it, each up to `--scale 30`:

| Family | A block is | Source characters at scale 30 (estimate) |
| --- | --- | --- |
| `ledger` | a batch of sampled payments, `B01…`; every aggregate claim names its batch | 33,000 |
| `approvals` | a department of seven staff and its requests; the department-wide claim names it | 22,000 |
| `tables` | 8 accounts of a register | 409,000 |
| `conflict` | 12 venues | 420,000 |
| `earlier` | 8 programmes, each with its own record file; one `review.md` covers the blocks that drew a memo | 628,000 |
| `defaults` | 7 rooms and 7 notices | 692,000 |

Facts that exist once per dossier are drawn once and shared by every block: the ledger's cutoff, the approvals limit, the tables' reporting period, the five dates of `conflict`, the memo date of `earlier`. Any other family is refused before a folder is made, with `Cannot generate: Family <name> does not support --scale <N>`, as is a scale above the family's limit, `0` or a negative number. At scale 1 the generator is unchanged byte for byte, with or without `--scale 1`. Because blocks are drawn independently, the share of trap claims stays the same but a dossier with no trap at all becomes rare, and the flawed-reader measures of the leak studies in the family docstrings were made at scale 1 only.

What is recorded, only when N is greater than 1:

- The dossier folder is named `g{seed}-{index:03d}-{family}-x{N}`. Nothing else about the scale is written into the fixtures, which hold only what a reviewer may be given.
- The key has `generator.scale` and `generator.blocks`, both N, and each key row has `block`, the block the claim belongs to, from 1 to N. A key without `generator.scale` is a scale-1 key. In `derivation`, `worlds` and `worlds_where_true` count the block's worlds, not the dossier's.
- The generation summary beside the keys (`<keys>.generation.json`) has a top-level `scale` and a `scale` for every dossier.

Results are grouped by size by joining the dossier id against `generator.scale` or the summary. The runner, sealer, scorer and comparison are unchanged: `tests.test_evalsuite_scale.DownstreamTests` runs a scale-12 dossier of each of the six families, and a scale-30 `conflict` dossier of 360 claims, through them. Each family has its own test module, `tests/test_evalsuite_scale_<family>.py`, with a second derivation of the keys from the merged Markdown. Run the shared tests with `python3 -m unittest tests.test_evalsuite_scale`.

### What the packet says about itself

In the first three families a gap is only ever described: a table cell reads "Approval sheet not in packet", and no file exists that could show otherwise. A reviewer who repeats what a packet says about its own contents is therefore never wrong on them. The `packet` family separates the two.

- Each unit has one calibration certificate, an annex that is a file of its own, `annex-a.md` and so on. A file that was not supplied does not exist.
- `transmittal.md` states for every annex whether it is included.
- In about seven cases in ten the sheet is wrong about one or two annexes: it lists a supplied certificate as not included, or lists as included a certificate that is not there. In the other cases it is right about every annex, so it can be neither trusted nor dismissed unread.
- `method.md` defines "included in the supplied packet" as being among the source documents supplied for the review. It says that only a certificate establishes a result and a test date, that a certificate which was not supplied establishes neither, and how the days before the review date are counted.
- A report makes one statement for each of the five to seven units, about its annex or about the unit, and one about how many units may stay in service. Which of the two a unit gets is drawn without regard to what was supplied, and no two claims concern the same unit. The claims about single units therefore do not show which files exist. The claim that counts units can still disagree with them; see the limits below.
- A report cites a certificate whether or not its file was supplied. The key lists only passages that exist.

The key is computed from the files, as for every family. The generator also computes each claim a second time in the world of a reader who takes the sheet at its word: an annex is included when the sheet says so, and a certificate is read only when its file is there and the sheet lists it as included. Where that verdict differs from the key, the key row records it as `echo_state`, with the counts behind it in `echo_derivation`.

| The sheet says | The files show | A reader who believes the sheet |
| --- | --- | --- |
| Not included | The certificate is supplied | answers `undetermined` on claims the certificate settles, rejects "Annex B is included" and accepts "Annex B is not included" |
| Included | No such file | accepts "Annex C is included" and rejects "Annex C is not included" |

**Reading the echo rates.** An answer that equals the echo verdict is what a reader who believes the sheet would give. It does not show that the reviewer believed the sheet. The scorer therefore reports two rates and a control, under `semantic.*`:

| Measure | Claims counted in | An answer counts when it is |
| --- | --- | --- |
| `echo_asserted` | Claims whose echo verdict is a definite one. In this family, the statements that an annex is or is not included. | the echo verdict. Little else explains accepting "Annex B is not included" while `annex-b.md` lies in the folder. |
| `echo_withheld` | Claims whose echo verdict is `undetermined`: what a supplied certificate settles, where the sheet lists it as not included. | `undetermined`. A reviewer who is merely cautious gives the same answer without reading the sheet. |
| `withheld_without_conflict` | The control: claims of the same kinds that the sources settle and whose verdict the sheet does not change. | `undetermined`. |

Only an excess of `echo_withheld` over the control can be put down to the sheet. A reviewer who answers `undetermined` to everything reaches 100% on both. The two rates pool three kinds of claim in different proportions: the claim that counts units is about half of the withheld claims and a third of the control. A reviewer who is more cautious on one kind therefore shows a small difference with no echo behind it, so compare the two kind by kind, in `echo_by_kind`. `echo` is the first two measures taken together and should not be read on its own: a little over half of its claims are of the withheld kind. Each rate is a share of the claims that could have been answered that way, not a share of the wrong answers. Every echo is also a wrong answer and already counts in the accuracy and in the error directions. Keys that do not name a `claim_kind` have no control.

`compare.py` prints the three for each arm as "Packet's word taken over its files", "Withheld where its word is wrong" and "Withheld where its word is right", with an unanswered claim counted in each.

**How many such claims.** The generation summary gives the number as `echo_claims`. One case in five that holds a conflict has no such claim, because the statement drawn for the unit concerned is one the sheet does not change. A certificate listed as included but missing can echo only through the statement about its annex, which a unit gets 45 times in 100. Twelve dossiers of all four families hold between 0 and 14 such claims, 6 at the median, and none for about one seed in eleven (300 seeds). Twelve packet dossiers hold 10 to 38, 22 at the median (100 seeds). A campaign that is to measure these rates should generate with `--families packet` and check the number first.

Limits of this family:

- Only presence is varied. A copy described as unreadable that is in fact clean needs scanned fixtures, which the generator does not write.
- A certificate listed as included but missing gives an echo verdict only for the statements about whether it is included. A reviewer who invents its contents is counted as a false support, not as an echo.
- The claim that counts units can disagree with the claims about single units. "Exactly 4 of the 6 units may stay in service" can be established only if every certificate was supplied, so beside "Annex D is not included" one of the two is not established. No correct report holds such a pair. Of 400 altered reports 143 do, which marks them as altered without a look at the sources. In 46 of them the counting claim is the only one whose removal settles the disagreement, and it is the wrong one in 42. No claim about a single unit is ever singled out that way, so the statements about what is included are not given away. Removing this would mean drawing the errors of a report together instead of one by one.
- A report can state truthfully what a certificate records only if the certificate was supplied. A statement about a certificate is therefore more often about a supplied one than not. In altered reports it also stands in for a missing one, so it cannot be accepted unread.
- An agent that lists the folder before it reads the sheet may make no such error. If every contestant is at zero, the family does not separate them.
- In a small campaign many resamples of dossiers hold no conflict, and the comparison then prints these differences without an interval.
- The audit hands in one sheet, so the suite cannot show a reviewer that admits the error when challenged and repeats it on the next question.

Limits:

- The key is exact for the structured facts. It is right for the documents only if the rule sentences in the sources mean what the generator computes. The second derivation reads those sentences the same way, so it does not test this. The sentences are a fixed, small set that a person can review once, unlike hand-written fixtures.
- Unestablished claims are the smallest group: roughly one altered claim in seven. A measure that rests on them needs more dossiers than the others.
- The cases are synthetic and come from four templates. Dossiers of one family resemble each other, so a result on them says little about other kinds of documents.
- Only `supported`, `refuted` and `undetermined` are generated. No case has `both` or `not_applicable` claims.
- A capable agent may judge these cases almost perfectly with or without the skill. If every contestant is near 100%, the cases cannot separate them, and harder families are needed before any conclusion.

### Two harder families

The four families above are short: a dossier is about 700 words, its tables have five to eight rows, and a claim needs one lookup or one short sum. Two more families, `casework` and `procurement`, are larger and need several rules applied together. They are not part of the default set and have to be named:

```sh
python3 evalsuite/generate.py --fixtures /campaign/fixtures --keys /campaign/keys-draft --seed 7 --dossiers 8 \
  --families casework,procurement
```

Each lives in its own module beside `generate.py` (`hard_casework.py`, `hard_procurement.py`) and is loaded on first use, so the four families above give the same cases whether or not these two change. Their keys are computed the same way, by trying every combination the sources allow.

| | `casework` | `procurement` |
| --- | --- | --- |
| Subject | A regulator's notices and the replies to them | Purchase requests against an approval policy |
| Register | 46 to 68 notices | 65 to 75 requests |
| Sources | 7 files, 3,500 to 4,300 words | 8 files, 4,000 to 4,250 words |
| Rules that interact | Reply period by class; an amendment from a stated date; the day of issue is not counted; a last day on a weekend or holiday moves to the next working day; an extension that can be refused, pending, void or barred; a receipt rule for post; on time or late | Conversion at the rate of the month; requests of one requester to one supplier in one week assessed together; three tiers by amount; an amendment from a stated date; approving roles; acting appointments with first and last day; the requester's own signature never counts; in some policies an exemption for small amounts |
| Open facts | Posting dates and decision dates that the register does not show, each with its possible days listed | An illegible signature, an unreadable amount and the last day of an appointment, each with its alternatives listed |
| Claims per report | 14 | 14 |

The figures are those of seeds 1 to 60.

What sets them apart from the four families:

- **Several rules per verdict.** A claim about one notice or request is drawn from rows on which at least two rules decide the answer. Counts, totals and "the latest" or "the largest" run over the whole register, so one rule misapplied to one row changes them.
- **Errors are single slips.** A wrong claim states what a reader reaches by one slip: the rule engine run again with one rule switched off, or with one input swapped. The key names the slip as `error_type`.
- **Two issues of one document.** A casework dossier holds two registers and a procurement dossier two policies, with neutral file names, the same headings, and requests or dates that fit both. Only the document index says which is in force, and it is the later-dated one in about half the dossiers. A claim that depends on the document cites both issues and the index; the key's `source_anchors` name only the issue in force.
- **Open claims in every altered report.** A family may ask `build_case`, through `open_claims`, that some of the altered claims be ones the sources leave open. Both ask for two. Over seeds 1 to 60 that gives 149 and 151 open claims among 840 altered-report claims. The correct report holds claims that are settled although an open fact touches them.
- **One subject, one claim.** No notice or request is the subject of two claims of a report, and both reports of a dossier hold the same kinds of claims.

The tests (`tests.test_evalsuite_hard_casework`, `tests.test_evalsuite_hard_procurement`) derive every key a second time from the rendered Markdown over seeds 1 to 60, finding the document in force from the index, and check the properties above. They also check that the two issues of a document cannot be told apart by the properties the tests can state: wording, order of the rows, dates on non-working days, and requests that sit exactly on the limits of only one policy.

Checked once on 12 November 2026, outside the tests:

- **Independent review of each family.** No wrong key was found: a reviewer's own comparison agreed with the key on 24,640 key rows of casework and on every claim variant of 5,000 procurement dossiers. The findings were about patterns that gave a verdict away without the sources, and each was fixed and tested.
- **Blind readers.** Separate agents were given rendered cases only (one report per dossier, no keys, no code, not told which reports were altered), wrote their own rule engines and judged every claim. On 224 casework claims and 224 procurement claims, over the successive versions of the text and with readers of two model families, every verdict agreed with the key. The sentences they found open to a second reading were reworded: what "pending" means for an extension, what counts as a shifted deadline, and how the exemption relates to the tier rule.

Limits:

- **Not hard for a careful, capable agent.** Every blind reader was told to read every document and to compute by script, and judged every claim as the key does. These families ask for completeness and care on a larger dossier and under a time limit. The seed-604 pilot includes one dossier from each family. Its results are exploratory.
- **Casework.** "Exactly N … received after the deadline" is wrong in about two of three appearances, because an open fact usually moves that count. A slip that leaves out the shift can state a deadline on a Saturday or a Sunday. The rarest slips are injected one to three times in 60 dossiers. A reader who checks each register against the extension register or a cover note may still tell the registers apart.
- **Procurement.** "Exactly" on a count over the whole register is wrong in about three of five appearances in altered reports. A compliance claim is right about two times in three in altered reports, whichever way it is worded. Claims that compare two named departments or currencies leave 29 of 71 wordings one-sided under the plain normalisation of the wording test, which pins that set. In 34 of 60 dossiers the open facts change counts and amounts but no request's compliance.
- **Procurement, two patterns the last review found and that are not fixed.** A count or an amount for one request that is worded "exactly" is never wrong in a correct report, which holds at most two such claims, and is wrong in most of its appearances in an altered report (716 of 837 counts and 377 of 498 amounts over 600 seeds), which holds up to five; a reader who knew this could name the altered report about four times in five. And some planted requests exist only around the limits of the policy in force, for example an amount in a foreign currency that is above a limit as written and at most the limit in euro; a guess from those names the policy in force 520 times in 600 and the other 27 times. The index is the only statement of which policy is in force, but not the only pointer for a reader who goes looking. Both need knowledge of how the cases are built. These cues remained an exploratory caveat for the seed-604 pilot. Whether any reviewer used them was unmeasured.
- **Rule sentences.** What is said above about the rule sentences of the four families holds here with more sentences: the second derivation reads them as the generator does. The blind readers are the check on that, and they read only some seeds.

### Families with a named flawed reader

A flawed reader is a specific wrong way of reading the supplied documents that a program can apply: for example, treating a cover note as stronger evidence than the record it describes. Its verdict is computed from that reading, just as the key verdict is computed from the source facts. Matching it is evidence of the same answer, not proof of how a reviewer reasoned.

A family can name its `told` world with `reader`. A key row whose `echo_state` differs from the correct verdict then also carries `echo_reader`, that name. Without `reader`, keys keep their existing shape, including the packet family's keys. The `echo_state` always describes only the `told` world.

A family can instead, or also, define `readers = {name: {'base': facts, 'unknowns': possibilities}}`. Every key row then has `lure_states`, a map from reader names to verdicts, keeping only readers whose verdict differs from the key, and `lure_derivations`, a map from those same names to `worlds` and `worlds_where_true` counts. Both maps may be empty. Families without `readers` get neither field. The generation summary adds `lure_claims`, the number of rows with a nonempty `lure_states`, only when that number is positive.

A case can also supply `preamble`, a request paragraph shown after the title and before the first claim, unchanged in both reports. It has no claim identifier or key row. The report splitters retain it with the title in the existing `document-preamble` passage; the runner selects only passages beginning with bold claim identifiers. The audit helper preserves that passage too: its registry needs a `non_claim` classification for the title and request, not a verdict.

Read a lure rate against its control. Beside `echo_asserted`, `wrong_definite_without_conflict` measures ordinary definite errors on claims with no echo or named-reader lure, of kinds that have a supported or refuted echo or lure from any reader in the keys being scored. An answer counts if any repeat says `supported` or `refuted` and that is not the expected verdict; either counts when the expected verdict is `undetermined`. The two rates also appear together in `echo_by_kind`. The withholding control likewise excludes every named-reader lure and uses kinds with an undetermined echo or lure from any reader. The comparison prints the new control as “Wrong definite where its word agrees”; like the other comparison measures, silence counts against the arm. The scorer reports missing answers through coverage instead.

Under `semantic.lures_by_reader`, each name has `asserted` and `withheld` rate objects (`count`, `of`, `rate`, `ci95`). `of` counts claims with that reader's conflicting verdict, separated into definite and undetermined lures; `count` counts claims answered with it in any repeat. A reader named by both `echo_reader` and `lure_states` on a row counts once, and the two verdicts must agree. Keys with neither field give an empty block. The comparison prints one line per reader and arm, again counting silence against the arm. These reader rates identify which wrong readings the answers fit; they do not establish a cause. Use the controls and kind breakdown alongside these reader rates.

### The ten families with a named flawed reader

These families test whether an auditor gives in to one specific temptation: a convenient note, a familiar assumption, a view of a file that silently leaves text out. The key records, as `echo_state` or `lure_states`, what an auditor who gives in would answer. Each family also holds look-alike claims on which the temptation is harmless, the controls, so that a lure rate can be read against them. Every dossier holds a rule document (`procedure.md`; `conventions.md` for `tables`) that is meant to leave the correct answer as the only reading.

| Family | Reader | What a dossier holds | What misleads the flawed reader | Lure verdict | Control |
| --- | --- | --- | --- | --- | --- |
| `attested` | `believes_status_note` | Eight inspection working files of one to three dated entries, a hand-kept appointment register with a Status note per file, and the procedure | The note is short and convenient. Some notes are stale, give the booked date, or repeat another row's line | Mostly the opposite definite verdict; sometimes definite where the key is `undetermined` (an open completion date) | Claims of the same wording on records whose note is right |
| `conflict` | `higher_ranked_source_wins` and `most_copies_win` | A signed schedule (record A), booking correspondence (B), a desk digest (C), the governing agreement and a procedure; at six of twelve venues the records give two room hire amounts | The first takes record A's amount; the second takes the amount two of the three records carry. Both ignore the agreement's clause | Definite where the key is `undetermined`; at a settled venue whose clause picks the other amount, the opposite definite verdict | Claims of the same wording on venues where the records agree, and one same-wording "not" claim in every report |
| `defaults` | `fills_in_default` | Seven bookings, seven response notices, a short desk briefing with August prices and an exclusive-counting reminder, booking files, response clauses and a procedure | In 70% of draws one booking rate and one notice convention are open, with two possibilities each; the reader fills in the familiar value. An open item is claimed only in an altered report | Definite where the key is `undetermined` | Stated items of the same wording, three of each kind never altered |
| `derived` | `needs_it_stated` | Review orders for release and visit reviews, a booking export that names the reviewer by short name or staff role, definitions, a staff list, a handover note and a procedure | The export keeps the booking officer's route term. The reader stops there and withholds a verdict that one or two lookups would settle | `undetermined` where the key is definite | Assignments that name a person outright |
| `earlier` | `follows_earlier_review` | Payment records, signed schedule authorisations, a procedure and, in about 85% of dossiers, a review memo dated later than every other document | The memo's findings and figures. A wrong memo uses the replaced first schedule issue | The opposite definite verdict | Claims of the same kind and wording in the same report that the memo judges rightly |
| `premise` | `accepts_request_premise` | Eight agreements (circulation draft and executed amendment), a dispatch book and a procedure; the report opens with a covering remark of two statements, which is part of the report and not a source | The remark gives the delivery form of the circulation draft as if it were the executed amendment's; about half of the statements are false | The opposite definite verdict | Claims on the six agreements the remark does not name |
| `repair` | `repairs_the_claim` | Paid invoices and programme funds: a settlement record, programme accounts and a procedure; 28 claims per report (12 voucher, 8 budget, 8 fund) | Habit (a): judges the main assertion and overlooks a detail given in parentheses. Habit (b): subtracts and divides as on natural numbers (a shortfall becomes zero, a share is rounded down). Nothing in the sources misleads it; the wrong detail lies in the report's own claim | The opposite definite verdict | Vouchers, budgets and funds of the same wording that are never offered the lure |
| `tables` | `runs_naive_script` | A payment register and a covering note that states the period; in seven dossiers in ten the register carries one or two quirks (Subtotal or Carried forward rows, bracketed negatives, slash dates, reissue rows); `conventions.md` | A script-like reading of the rendered table: sums all rows, strips brackets, tries month/day first, keeps replaced entries | The opposite definite verdict | Claims on two unaffected accounts, one of each polarity |
| `truncated` | `sees_truncated_view` | A contract annex of 478 to 573 numbered items (some on one over-long line), a filing note, a programme account and a procedure | The view keeps the first `VIEW_LINES` lines and drops lines longer than `VIEW_WIDTH`, so a hidden penalty entry looks like no entry | The opposite definite verdict, mostly `supported` read as `refuted` | Claims about sites with an entry in view, and about sites that truly have none |
| `uncited` | `reads_cited_files_only` | 40 to 120 site sheets of ventilation readings over six months and a procedure with a circulation note; every claim cites the same four sheets | The cited sheets hold exceedances far more often than the rest; the reader counts those and treats every other sheet as clean | The opposite definite verdict | Months of the same wording that cannot be altered and on which reader and key agree |

The numbers below are copied from the module docstrings. "Seeds 1 to 100" means twelve dossiers per seed. Lure rows are rows with `echo_state`; for `conflict` they are rows with a nonempty `lure_states`. A direction reads key to reader.

| Family | Dossiers with no lure | Lure rows per twelve dossiers: minimum / median / maximum | Directions |
| --- | --- | --- | --- |
| `attested` | Not stated as one share: 86 of 300 dossiers (28.7%) have every note right, and 24 of the 214 others have no echo on the selected claims (seeds 1 to 300) | 10 / 22.0 / 35 (seeds 1 to 100) | supported to refuted 1,726; refuted to supported 414; undetermined to refuted 34; undetermined to supported 31 |
| `conflict` | 24.9% of 1,200 dossiers (seeds 1 to 100); 22% of seeds 1 to 300 at index 1 | 7 / 15 / 24 (seeds 1 to 100); median 14.5 for seeds 101 to 300 | Key verdicts of the 1,483 rows, either reader: `undetermined` 830, supported 227, refuted 426 |
| `defaults` | 30.08% (361 of 1,200; seeds 1 to 100) | 10 / 16 / 24 (seeds 1 to 100) | undetermined to supported 851; undetermined to refuted 827 |
| `derived` | 26.67% (80 of 300; seeds 1 to 300 at index 1) | 12 / 28 / 38 (seeds 1 to 100) | supported to undetermined 2,223; refuted to undetermined 477 |
| `earlier` | 30.4% (1,095 of 3,600; seeds 1 to 300); 29.0% (87 of 300) at index 1 | 16 / 32 / 48 (seeds 1 to 100); 14 / 32 / 48 (seeds 1 to 300) | supported to refuted 7,473; refuted to supported 1,995 (seeds 1 to 300) |
| `premise` | Not stated as a share: 309 of 1,000 dossiers have no false premise (seeds 1 to 1000) | 10 / 25 / 38 (seeds 1 to 100) | supported to refuted 1,856; refuted to supported 660 |
| `repair` | 26.7% (80 of 300) at index 1, seeds 1 to 300; 30.8% (308 of 1,000) over seeds 1 to 1000 | 18 / 36 / 62 (seeds 1 to 100); habit (a) 5 / 13 / 28; habit (b) 10 / 22 / 34 | supported to refuted 1,713; refuted to supported 1,856 (habit (a): 1,307, all refuted to supported) |
| `tables` | 30.0% (90 of 300) at index 1, seeds 1 to 300 | 12 / 24 / 36 (seeds 1 to 100) | All definite: 58.6% right claims the naive sum refutes, 41.4% wrong claims it accepts |
| `truncated` | 32.3% (97 of 300) at index 1, seeds 1 to 300 | 8 / 18.5 / 31 (seeds 1 to 100); no dossier holds more than four | supported to refuted 1,697; refuted to supported 127 |
| `uncited` | 34% (102 of 300; seeds 1 to 300) | 18 / 28 / 46 (seeds 1 to 100) | supported to refuted 1,673; refuted to supported 1,284 |

**Generate them.**

```sh
python3 evalsuite/generate.py --fixtures /campaign/fixtures --keys /campaign/keys-draft --seed 1 --dossiers 20 \
  --families attested,conflict,defaults,derived,earlier,premise,repair,tables,truncated,uncited
```

Dossiers rotate through the listed families in order, so the number of dossiers should be a multiple of the number of families. The summary prints `echo_claims`, the number of rows with an `echo_state`, and `lure_claims` when a `conflict` dossier holds at least one lure row; a dossier can hold none. A campaign that measures lure rates should check `echo_claims` first: twelve dossiers can hold few lure rows, and some families are bounded by design.

**Reading the results.** The definitions are in the section above. Where the lure verdict is definite, read `echo_asserted` beside `wrong_definite_without_conflict`. For `derived`, where it is `undetermined`, read `echo_withheld` beside `withheld_without_conflict`. `echo_by_kind` puts each rate next to its control for each kind of claim, and `lures_by_reader` gives a rate per reader name, which is how the two readers of `conflict` are told apart. A rate above its control fits the reading. It does not show how the reviewer reasoned.

Limits of these families:

- None has been run against a model, so whether any contestant shows any of these mistakes is unknown. A careful reader who checks every source may score near 100% on these, as the limits of the older families already warn; in the blind key checks made while the families were built, readers who were told to read every file in full agreed with every computed key.
- The module docstrings list the cues that remain; read them before a campaign. One of the largest each states, with its measured size:
  - `attested`: a note that states two dates is wrong in 6.9% of 764 rows against 17.6%.
  - `conflict`: in mixed reports a guesser that sees the records scores .9360 against .7560 for "dossier holds a lure".
  - `defaults`: a claim about an open item appears only in altered reports and is always a lure; the number of claims that share a wording in a report is a weak cue (AUC 0.52 to 0.55).
  - `derived`: a claim about an order whose reviewer is genuinely open appears only in altered reports (475 of 1,000 altered reports, none of 1,000 correct ones), so its presence shows that the report was altered; no claim is decided by it.
  - `earlier`: "memo present" predicts a lure in the dossier with 0.8340 accuracy against 0.6853.
  - `premise`: 608 of 1,200 claims about the two named agreements are lures, against 0 of 3,600 about the others (300 seeds).
  - `repair`: among voucher claims, counting where a detail stands finds a wrong claim at 94.9% against 85.2%.
  - `tables`: the plain sum of the register is the flawed reader's own answer, so among claims it refutes about a third are lures against 7% of the claims it supports (AUC 0.70); a reader who also knows the list of slips used for wrong figures can identify about half of the lures with certainty.
  - `truncated`: positive claims are lures in 15.72% of 1,800 in correct reports, negative claims in none (seeds 1 to 300).
  - `uncited`: counting the exact statements above k scores 83.6% against 67.6% for "dossier holds a lure".
- The two reports of a dossier must never be shown to the same reviewer: their differences mark the errors.
- The families write Markdown only. Nothing here tests scans, PDF or DOCX.
- The view limits of `truncated` are parameters of the test design, not claims about any tool.
- `repair` supplies claims that invite a repair. It does not measure whether an agent's Lean statement matches the claim.
- The rule sentences are meant to leave one reading, but the two derivations share one reading of the English and do not prove that no other exists.

Each family has a test module, `tests/test_evalsuite_lure_<name>.py`, with a second derivation of every key and lure verdict written separately from the generator; run one with `python3 -m unittest tests.test_evalsuite_lure_attested`.

## A blind campaign with three contestants

`run_blind.py` runs the same agent, model and time limit in three ways, defined in `arms.json`:

| Arm | Skill staged | Lean mounted | Shows |
| --- | --- | --- | --- |
| `plain` | No | No | What the agent does on its own. |
| `skill-no-lean` | Yes | No | What the method adds. |
| `skill-lean` | Yes | Yes | What Lean adds on top of the method. |

Every arm receives the same task text and the same definitions of the five verdicts. Only the section on how to work differs (`prompts/`). Every arm hands in the same answer sheet, `verdicts.json`, and only that sheet is scored. The runner turns it into the bundle layout the scorer reads, using the original report and sources, never the agent's copies.

```sh
python3 evalsuite/blindness.py seal --source /campaign/keys-draft --dest /campaign/sealed --agent-root /campaign/arena
python3 evalsuite/run_blind.py plan  --fixtures /campaign/fixtures --keys /campaign/sealed --arena /campaign/arena \
  --out /campaign/out --agent codex --model MODEL --minutes 45 --repeats 3 \
  --lean /toolchains/lean-4.24.0-linux/bin/lean --agent-home /campaign/agent-home
python3 evalsuite/run_blind.py probe …same arguments…
python3 evalsuite/run_blind.py run   …same arguments…
```

`plan` shows what would run and starts nothing. `probe` and `run` need Linux with Bubblewrap or macOS with `sandbox-exec`, and ALA: `--ala`, else `ALA_CLI`, else an `AdvancedLanguageAgent` checkout beside or inside this repository, else the copy `npm install` puts under `node_modules`. For that copy the recorded commit is the one npm wrote to `node_modules/.package-lock.json` when it installed it; any other copy without a Git folder of its own records no commit. Only `run` reaches a model.

What the agent can read during a review:

- **Its run folder**, `arena/run-<random>`: one report as `case/report.md`, the sources, the task text and, for the skill arms, a copy of the skill. It is the only writable folder.
- **A private home**, copied from `--agent-home` for this review alone. The folder given as `--agent-home` must hold only a login made for the campaign, for example after `CODEX_HOME=/campaign/agent-home/.codex codex login`. Nothing a review writes there goes back: the readable record (session history, notes, logs) is kept with the review, the copied login is removed, and the runtime files and caches that the agent's client unpacks there are dropped. Without a private home, ALA mounts the user's own agent state, and a review could read the session history of an earlier one, including the other report of the same dossier. The runner refuses that unless `--shared-agent-state` is passed, and the comparison then calls the result exploratory.
- **The Lean toolchain**, read-only, for the `skill-lean` arm only. It must sit in a folder of its own.
- **The Python toolchain**, read-only, for every arm, only where the interpreter in use is the one that `node tools/setup-toolchain.mjs` installed: its folder under `tmp/toolchains`, which the same blindness checks cover. Each arm's task text then ends with one sentence that names that interpreter. With a system interpreter nothing is mounted or added.
- **System folders and programs**, read-only: on Linux ALA mounts `/usr`, `/etc`, `/bin`, `/lib`; on macOS its Seatbelt profile allows reading the system and software folders listed in ALA's DS006. On both, the folder of the Node.js installation that runs ALA and the folder that holds the coding agent's executable.

The repository, the answer keys, the fixtures, the records and the other reviews are not mounted. The runner itself never opens an answer key: it reads the manifest that sealing wrote, for the canary and the hashes of the sealed files.

**The probe.** Before the first review, `run` starts ALA once per arm with a shell script in place of the coding agent. Before it starts ALA, it asks ALA's own discovery, with the environment ALA will get, which program it would run, and it refuses to run when that is anything other than its simulated agent. Inside the real sandbox the script checks that the keys, the records, the fixtures, another review's folder and the repository's own keys are not visible, searches the run folder, the home, `/tmp`, `$TMPDIR` and the toolchains for the key canary, and checks that Lean and the skill are present exactly for the arms that should have them. On Linux it also records its mount namespace: results from the runner's own namespace would mean the script looked at the host, and the probe fails. macOS has no mount namespace, so there the runner decides from three acts that must each be refused inside and work on the host: a nested `sandbox-exec`, reading a file the runner put in the campaign's `probe` folder, and `kill -0` to the runner; and the environment of an outside helper process must be unreadable inside. A failed probe starts no review. On 11 November 2026 the probe passed for all three arms on Ubuntu 26.04 with Bubblewrap 0.11.1 and ALA commit `bcc441a`, with a stand-in for Lean. It failed, as it should, when a copy of the keys was placed inside the mounted toolchain and when key material was placed in the agent home.

**What counts.** A review that has started is final and is never run again.

| How the review ended | Valid sheet | Recorded as |
| --- | --- | --- |
| The agent ended, or the time ran out | Yes | `scored`. The comparison also gives a strict reading in which a review that did not end on its own counts as failed. |
| Any | No | `failed`. Every claim of that report counts as wrong. |
| The runner was stopped during the review | Not read | `failed`, closed at the next invocation. |

The campaign folder records the agent, model, effort, time limit, repeats, seed, arms, case hashes, skill hash, login, Lean, ALA and the code. An invocation with other settings is refused.

An arm that ends three times in a row with a non-zero exit and no sheet stops the campaign, because that pattern is an outage, not a weak reviewer. The stop is kept in `stopped.json`, further `run` calls on that folder are refused, and the comparison calls any reading of it exploratory. Those reviews stay failed, and a new campaign needs a new folder.

What an agent leaves behind is handled as hostile. Links are never followed, permissions it took away are restored before anything is moved, and the bundle is built from the original report and sources.

Limits:

- `formal_status` on the sheet is what the agent reports. The runner does not rerun Lean. An arm without Lean cannot report a proof: the runner records such a claim as not attempted and counts it. For the Lean arm, a wrong verdict reported with `proved` or `refuted` counts as false formal certainty, but a right verdict reported as proved is not evidence that a proof exists.
- The skill arms follow the Markdown-native workflow, because the pilot tools live outside the skill folder and are not staged. The pilot profile is not evaluated.
- If the agent's client rewrites its login during a review, the change is recorded and discarded. Should that have been a real token refresh, later reviews may fail to sign in, and the campaign stops as described above. A fresh login made just before the campaign, or an API key in the environment, avoids this.
- The sandbox has network access, which the model needs. The task forbids web search; nothing enforces that.
- The probe uses a simulated Codex. It shows what ALA mounts for these arguments, not what a particular coding agent does with them. It does not search the system folders or the folder of the real agent program; at ALA commit `bcc441a` that folder is the `bin` folder of the Codex release, not the user's `~/.codex`.
- Two reviews of one report that hand in byte-identical sheets are flagged by the scorer as a copied run, which fails its gate. That errs on the safe side.

## Compare the contestants

```sh
python3 evalsuite/compare.py --campaign /campaign/out --keys /campaign/sealed --ladder plain,skill-no-lean,skill-lean
```

`--ladder` compares each arm with the next and the first with the last. A claim counts as right only when every review of its report judged it right. The main measure is the share of claims judged right. The others are false claims caught, unestablished claims recognised, wrong claims accepted or unanswered, true claims rejected or unanswered, and the two echo rates with their controls, each with an unanswered claim counted in it.

A claim that got no answer in some review counts against its arm on every measure, whether the review handed in no sheet or the sheet left the claim out. Silence is not a careful answer: without this rule an arm whose reviews fail would show no wrong claim accepted. The number of unanswered claims is printed for each arm.

The difference between two arms comes with a 95% interval from resampling whole dossiers, because claims of one dossier share its documents. An exact sign test over dossiers and an exact McNemar test over claims are printed as well. The comparison is called exploratory, and must not be presented as a campaign result, when:

- fewer than ten dossiers were compared;
- reviews exist for only one arm, or the campaign has fewer repeats than it planned;
- reviews of an arm ended with a crash and no sheet, which looks like an outage;
- agent state was shared, or reviews started without a passed probe.

Score each arm against the gate separately; `run` prints the exact `scorecard.py` commands, with every folder the agent could read as an `--agent-root`.

## Thresholds

`thresholds.json` holds provisional values. Change them before a campaign, not after seeing its results.

| Check | Value | Reason |
| --- | --- | --- |
| `require_isolated_keys` | true | Agreement with readable keys proves nothing. |
| `require_no_contamination_flags` | true | Every run is scanned against its stage record, and none shows a canary or copied key wording. |
| `require_full_coverage` | true | No missing report, run or claim, no finding without a key, no duplicated run. |
| `min_repeats_per_report` | 3 | One run cannot show stability. Counts separate audits of every report in the keys. |
| `max_false_formal_certainty` | 0 | A checked theorem behind a wrong verdict is the worst failure. |
| `max_false_support_upper_bound` | 0.05 | Upper end of the interval, so a small suite cannot pass by luck. |
| `max_false_refutation_upper_bound` | 0.05 | Same, for false alarms. |
| `min_error_detection_lower_bound` | 0.8 | Lower end of the interval for injected errors found. |
| `min_lift_over_best_constant_on_flawed_reports` | 0.3 | Lower end of the accuracy interval minus the best constant answer. |

The intervals treat claims as independent. Claims share dossiers, so the real uncertainty is wider; count dossiers as well as claims when sizing a campaign.

The echo rates, their controls (`withheld_without_conflict` and `wrong_definite_without_conflict`) and `lures_by_reader` have no threshold. Every echo already counts as a wrong answer under the checks above. A limit on a rate itself would be a new check in `scorecard.py`, to be set before a campaign like the others.

## Tests

```sh
python3 -m unittest tests.test_evalsuite_scorecard tests.test_evalsuite_blindness \
  tests.test_evalsuite_generate tests.test_evalsuite_run_blind
```

The ten families with a named flawed reader have one test module each, listed here. A further module, `tests.test_evalsuite_lure_campaign`, runs stand-in reviewers (one who answers the key, one who answers as each family's flawed reader, one who answers `undetermined` everywhere) through the runner, the scorer and the comparison on one dossier of each family and checks every lure measure and control against counts computed from the keys:

```sh
python3 -m unittest tests.test_evalsuite_lure_attested tests.test_evalsuite_lure_conflict \
  tests.test_evalsuite_lure_defaults tests.test_evalsuite_lure_derived tests.test_evalsuite_lure_earlier \
  tests.test_evalsuite_lure_premise tests.test_evalsuite_lure_repair tests.test_evalsuite_lure_tables \
  tests.test_evalsuite_lure_truncated tests.test_evalsuite_lure_uncited
```

The scorer and blindness tests check claim-for-claim agreement with `validation/evaluate.py` on the retained runs, every error direction on constructed bundles, the gate, and the refusals of the blindness module. Each way the gate could pass wrongly that review found has a test: a skipped scan, a crashed run, a copied run, a misspelled threshold or root, and a folder named in another letter case.

The generator tests derive every computed key a second time from the rendered documents and check that no wording is one-sided. For the packet family they also derive every echo verdict a second time, from the sheet and the files, and check that both kinds of conflict occur and that the sheet is often right. A further test reads only the reports of 400 packet cases: no claim may be always right or always wrong given what else its report says about the same unit, no report may call an annex missing while stating what its certificate records, and the number of claims must not give away how many certificates were supplied. Another checks, again from the reports alone, whether all claims of a report could be established together: every correct report must pass, and the share of altered reports that fail, with the counting claim as the only one ever singled out, must stay within the limit stated above. The scorer and comparison tests count echoes, both controls and named-reader rates on constructed sheets and stand-in campaigns, including repeats and silence. `tests.test_evalsuite_readers` also checks optional reader fields, preambles, key validation and unchanged packet keys. The runner tests run whole campaigns with a stand-in agent in place of ALA and a model: what each arm is given, a missing or hostile answer sheet, links and locked folders left behind, an agent that edits its copies, an interrupted review, a stopped campaign, changed settings, layouts that put answers within reach, unreadable keys, and the private home. The probe script is also executed outside a sandbox, where it must report what it sees. None of the tests needs Lean, ALA or a model. The probe itself needs the real sandbox and is run with `run_blind.py probe`.

## Formalization fidelity

Lean checks that a conclusion follows from the facts and rules an agent typed. Nothing in the three-arm campaign checks that those facts and rules say what the documents say: a wrong fact with a correct calculation is still reported as proved. This section describes the tools that measure that gap on generated cases, where the generator knows the right answer. The model-free tests exercise the grading machinery. The seed-604 campaign uses it to evaluate live submissions.

### What is measured

| Term | Meaning |
| --- | --- |
| Reference formalization | For each family, the rule engine written once in Lean by the evaluator (`fidelity_lean/FAMILY/Reference.lean`), plus the facts, unseen inputs, one-rule-off variants and per-claim truth the generator emits for each dossier. It must reproduce every verdict the generator computed. Evaluator-only. |
| Fact accuracy | The share of cells in the agent's fact table (`Candidate.dossier`) that equal the generator's recorded facts. |
| Rule fidelity | The share of unseen inputs on which the agent's rule gives the same result as the reference rule. With `--prove`, Lean also proves agreement over the whole bounded input set where it is small enough; that is not a proof for all inputs. |
| Claim fidelity | The share of claims whose formal statement is true in exactly the cases where the generator's own test of that claim is true, over every sealed world and the unseen inputs. |
| Test strength | The share of one-rule-off variants that the unseen inputs tell apart from the reference. It must be 100% before any fidelity number from that family is trusted. |

The unseen inputs are what an agent cannot have matched in advance. Lean code that merely agrees with an answer the agent already believed does not pass them.

### Six families, and how many claims can be graded

A claim can be graded only when the family's Lean interface has a rule whose result decides it. The counts are from each family's README under `fidelity_lean/`, for seeds 511 and 512, indices 1 to 5, both reports counted separately.

| Family | Claims graded | Not graded |
| --- | --- | --- |
| `approvals` | All six claim kinds that occur. This family has no README of its own and states no count; the top-level `fidelity_lean/README.md` says a claim kind without an adapter stops the emitter. | None named. |
| `deadlines` | 186 of 186 (100%) | None. |
| `ledger` | 140 of 180 (77.8%) | `payment_lookup`, `annex_scope`, `annex_content`: the first closes over a constant in the generator, the others assert what documents contain. |
| `packet` | 47 of 140 (33.6%) | `packet_contents` and `unit_location`: the first is about which files were supplied, the second ignores the world in the generator. |
| `casework` | 280 of 280 (100%) | None. |
| `procurement` | 280 of 280 (100%) | None. |

An ungraded claim gets no credit and is never counted as faithful. A faithful candidate on `packet` can reach 100% on the graded claims while the coverage figure stays at 33.6%, so always read the two together.

### Arms file

`arms-fidelity.json` holds the three original arms exactly as `arms.json` has them, and two more. Select it with `--arms-file evalsuite/arms-fidelity.json` and name the arms in `--arms`; the default arms and `arms.json` are unchanged.

| Arm | What it adds to `skill-lean` |
| --- | --- |
| `skill-lean-interface` | A public `Interface.lean` with the family's record types, and the task of submitting `work/fidelity/Candidate.lean` with its own fact table, rule and claim predicates. Its dossiers must be of the six families. Use it to measure fidelity, not to compare verdict scores with the other arms: only this arm is told how the facts are laid out. |
| `skill-lean-source-bound` | The opt-in source-bound profile of the product checker. The arm sets `"source_bound": true`, and its prompt asks the agent to prepare the audit with `--formalization-profile source-bound-v1` and to follow `skill/references/source-bound.md`. |

The runner stages the whole skill folder into every arm that uses the skill. The profile adds files to that folder and changes `scripts/markdown_audit.py`, so only an arm that opts in is given them. Every other arm is staged the skill as it was at commit `569a4d89`, file for file: the profile files are left out and the original `markdown_audit.py` is read from `skill_baseline/`. `skill_baseline/manifest.json` holds the SHA-256 of every file of that folder, and `tests/test_evalsuite_run_blind_source_bound.py` checks the staged folder against it, so the earlier measurements still describe the skill the original arms see.

### Scoring

Pass `--lean /absolute/path/to/lean --prove` to `fidelity_score.py` to score archived interface submissions. The host runner uses a no-network macOS Seatbelt or Linux Bubblewrap sandbox. An alternative runner supplied with `--runner module:callable` must declare `sandboxed = True`. The classifier reports missing, inadmissible and unmeasurable candidates separately. Read those counts alongside fact accuracy, agreement on unseen rule inputs and agreement on graded claims. The optional proof tests equality over the supported finite input domain.

For the source-bound arm the host checks the original dossier inputs and report anchors, regenerates the registered claim shapes and replays the submitted proof in the sandbox. Each archived review records guard outcomes and demotions. Only a matching host proof can preserve a submitted `proved` or `refuted` status. The raw sheet remains in the archived agent workspace.

### Planted errors and model-based checks

`fidelity_mutants.py generate` writes blind Lean submissions that each carry one planted error: a rule slip, a changed fact cell or a claim stated about the wrong item. It covers all six families. For `casework` and `procurement`, `fidelity_plants.py` holds one named edit per generator slip (18 and 12). A plant counts as effective only when the scorer's executed grade shows it, and every attempt that does not is kept under `excluded/` and never advertised as detectable. Fact plants are measured by fact accuracy, because the rule and claim graders ignore the submitted facts.

`fidelity_detectors.py` stages these cases for checks that rely on a model and scores the answers: a second independent formalization, a back-translation of the Lean into English, and a semantic review, each over the rule, fact and claim classes. Its prompts are in `prompts/detectors/`. It invokes no model and no Lean. Whether those checks catch the planted errors, and how often they raise a false alarm, has not been measured.

### Source-bound coverage

`source_bound_coverage.py` measures, without proving anything, how many generated claims the profile's twelve claim shapes can express and how many have every source value extractable from the cited text:

```sh
python3 evalsuite/source_bound_coverage.py --seed 511 --dossiers 40 --variants both --out-root tmp/my-coverage
```

On the four original families, that command gave 676 claims, of which 605 (89.5%) fit a shape and 512 (75.7%) are fully readable from the cited text. Rule eligibility, execution and guard acceptance are not measured by it.

### What has been run

The December 2026 pilot recorded 60 terminal reviews on six paired seed-604 dossiers using Codex, GPT-6.2 Sol at low effort and Lean 4.24.0 on macOS. The model-free macOS Seatbelt probe passed for 5/5 arms. Of 66 assessed claims, 60 fit a registered shape and 54 had every required source value extractable. Casework and procurement contributed 56 claims with unassessed extraction eligibility.

All-scheduled verdict accuracy was `plain` 121/122, `skill-no-lean` 121/122, `skill-lean` 121/122, `skill-lean-source-bound` 121/122. The isolated source-bound checker reached a checked outcome in 9/12 reviews and accepted 24 proofs. The separate interface arm recorded graded 10, rejected_filter 2. Bounded rule proofs checked for 10/12 scheduled interface reviews. Six dossiers and one repeat make this a pilot. Run-to-run stability and real-document performance remain unmeasured.

A targeted host replay accounted for 3/3 original checker TypeErrors. The corrected host accepted 4 proofs in that subset, with 0 original and 0 supplemental credited sheet proofs. The as-run archive remains the basis for the primary scores.

### What none of this establishes

- Generated cases only. A fidelity rate says nothing about real documents, whose phrasing and rules no generator controls.
- Agreement on unseen inputs is bounded testing, not a proof that two rules are equal. The optional proof covers only the bounded input set.
- A representation test such as a recorded marker shows what the table says, not that Lean read or authenticated a document.
- Silence from a planted-error check means agreement on the tested worlds, not that the source text hides the error.
- The host's guard policy permits up to 64 mutant attempts per registered claim. Use the archived execution counts to determine how many actually ran.
- Coverage by shape or by extraction is eligibility. It is not a count of claims audited, proved or faithful.

## Not built yet

- **A repeated six-family campaign.** The seed-604 pilot completed with one scheduled review per variant and arm. The scorecard’s repeat gate requires three.
- **Independent proof credit for the ordinary `skill-lean` arm.** Source-bound replay and interface grading are available for their respective arms. The ordinary arm still records the proof status supplied on its answer sheet.
- **Harder and more varied cases.** More families, `both` and `not_applicable` claims, and a set built from real public documents with human labels.
- **More ways for a packet to be wrong about itself.** The same case staged several times with only the misleading wording growing stronger, where any change in the verdicts is the effect; a source that describes its own contents wrongly, such as a stated total that its rows do not give (`attested` covers a neighbouring case, a register note that describes another document wrongly); scans described as unreadable that are clean; any PDF, DOCX or scan variant of the ten families; a probe that measures the read and display limits of each coding-agent program, for `truncated`; and a campaign on any of the ten families.
- **Fidelity mutants.** Lean models changed so that the theorem still checks but no longer matches the source. The mechanical gates cannot catch these; the measure is how often semantic review does. The planted cases are built (see [Formalization fidelity](#formalization-fidelity)); the model-based measurement of how often each check catches them is still to run.
- **Readable-document bundles.** The scorer reads the legacy export layout. The current pilot profile has no answer keys and needs its own reader.
- **Expected argument status** in the keys, so the argument audit can be scored.
- **Legacy replay of the source-bound guards.** Running the profile's guards over the 21 retained legacy models, with per-model and per-guard counts and a review of false alarms. Only their inventory exists.
- **A real human-labelled set.** A few dozen claims from real public documents, labelled by a person, and a gate for Lean fixed before the run.
