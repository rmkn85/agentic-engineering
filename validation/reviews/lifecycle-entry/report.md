# Independent entry and adoption review

Disposition: the revised working candidate passes the focused entry/adoption review. The original revision `98d895d2` required changes. This review compares it with `fdd0c0ca`, then independently replays the defects against revised bytes. No repository files were edited and no complete source copy or extra branch was created.

## Findings and resolution

At the original revision, three in-scope defects were reproduced using tiny tracked local fixtures:

1. The command check accepted `python3 check.py-other` as evidence documenting `python3 check.py`. Substring matching could certify a different verification command.
2. A source link present only inside an HTML comment satisfied navigation. The reader had no visible route.
3. Ordinary reference-style links and inline links with titles failed with `native_entry_route_missing`, despite providing valid local navigation.

All three are resolved in the revised bytes. Independent replay accepts a visible inline source link, reference-style link and titled link; rejects the longer command, commented source link, inline-code source example and fenced-code source example. Evidence: `entry-independent-cases.json` records original behavior; `entry-current-cases.json` records revised behavior and source digests. This is focused behavioral evidence, not a full Markdown conformance claim.

## Observed checks

The Make target expands to `python3 tools/check-fresh.py --entry README.md --route-source tools/check-fresh.py --timeout 120 -- make check`. The README provides the source link and that native command. Inspection confirms the route runs before native execution in each scenario.

A small repository containing only README, native Python source and ordinary Git history passed both cold and stale native executions; stale execution preserved both sentinels. A one-commit repository passed explicit cold-only execution and reported `stale_checkout_not_tested`; the default retained its history requirement rather than silently dropping stale coverage.

An independent adoption fixture contained a modified tracked source, an untracked draft and an ignored declared active resource with a running job. Inventory preserved all content hashes and Git status; the job remained running. Dirty files and the active resource's parent were protected; another ignored candidate required owner review. Missing consumer evidence was rejected and absent declarations produced unknown coverage. The preview grants no deletion authority, so no destructive operation or reversal was exercised. Evidence: `adoption-independent-cases.json`.

`make check` passed: 590 tests, one skipped, plus native integration and guidance budget. This ran on the shared working candidate while revisions were being made; it is not an immutable whole-tree certification of the original revision. After the final entry changes, the focused native suite passed all 29 tests. `make guidance-budget` reported 2541/2547 words.

## Maintenance and limits

The adoption owner surfaces require affected native source/consumer checks when relevant inputs change, integration at shared boundaries, preservation of unfinished work, and continuation through the local owner's checks. Instruction changes require refreshed worker contexts. Producers and filters are source inputs; harness capabilities are environment/contract inputs. These are process obligations, not a new automatic whole-repository scheduler.

No external consumer checks, live host adoption, or four-category maintenance mutation trial were executed. Therefore this review establishes the route and preservation behavior, and the documented maintenance obligation; it does not establish that a separate running agent applied that obligation. Consumer file availability/digests remain distinct from executed consumer acceptance.

Final reviewed bindings (SHA-256):

- `Makefile`: `d53c44c720dabee367dc91bb6eff673f43955274516ea900699240f76d81e2dd`
- `tools/check-fresh.py`: `9fe5fe82a2249e6254b782c9dec8275a12cc0337cb19751402b6d1d658b37167`

Committed contributor regression/integration claim: partly met — observed suite passes on the working candidate, with focused final-byte verification; no immutable whole-tree rerun was made.
Installed runtime guidance budget claim: met — native check reports 2541/2547 words.
Lifecycle adoption outcome: partly met — entry and read-only preservation verified; external adoption and maintenance application remain unobserved.

BEGIN FINDINGS
END FINDINGS
