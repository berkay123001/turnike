# Checkpoint comparison: infrastructure retry

The first attempt completed all four 400-example validation runs and wrote the frozen selection (`gate5`)
before diagnostic inference. A transient Colab monitoring connection failed; the first launcher treated
that single connection loss as fatal and stopped the still-running VM. This was a launcher defect.
Periodic local snapshots preserved all validation records, their summaries, selection.json and completed
gate5 diagnostic files. First-attempt measured spend: 2.11 units (14.67 → 12.56), session confirmed stopped.

The launcher now retries monitoring failures while the independent budget watchdog stays active.
A regression test injects “Connection was lost.” and verifies polling continues to completion.
The diagnostic retry uses session `g7check2`. There is no new training, checkpoint choice, threshold,
prompt, label change or independent second experimental trial. The selection result is reused byte for byte.
Only complete, hash-pinned diagnostic files are reused; incomplete files are recomputed.

For transport, three adapter files are losslessly XOR-encoded against step310. Reconstruction is checked
against the original full-file SHA256 on the VM before inference. This changes transfer bytes only,
not weights or model arithmetic. The source checkpoints are untouched.

Operational amendment announced to the owner: total budget ceiling becomes 6.5 units for both attempts,
including upload repetition. Retry guard remains 3.5 units with a 4-unit per-attempt reserve/cap;
first-attempt conservative elapsed-time estimate plus retry guard fits under the combined ceiling.
No experimental selection criterion was changed after seeing scores. All later diagnostics remain
post-selection, known-set diagnostics, not an independent blind test.

`gate7_checkpoint_retry_manifest.json` pins the retry transport, executable versions, reused files and
the original adapter hashes. Original experiment/first-attempt manifests remain as the audit record.

## Second preparation defect and bounded continuation

The next attempt reached FP-modes and exposed an incorrect `canonical=True` setting: entry rows ask only
instruction_trust, whereas the three-question canonicalizer requires every question. The original gate7
scorer used the native FP-mode questions. Corrected to `canonical=False`; all 1,026 diagnostic rows then
passed schema preflight before session `g7check3`. All four development results and selection remain unchanged.
After the first two attempts the measured balance was 11.07 (3.60 spent). The final attempt has guard 2.8;
the combined ceiling remains 6.5 units. Source manifest: `gate7_checkpoint_retry2_manifest.json`.

To avoid computing an already measured model again, step310 diagnostic predictions are reused from the
completed gate7 training evaluation, outside the protected original `eval/preds_*` files. This is an
explicit exception to this exploratory protocol's initial new-outputs-only choice, not a blind test.
All eleven datasets have identical ID sets/counts and identical effective question schemas (including
field keys and option order); references use TG keys and raw probabilities without permutation averaging.
Source hashes are pinned in `gate7_checkpoint_reference_reuse.json`. The immutable source model is the
same final adapter. Neither model selection nor labels are changed. Newly computed step250/300 diagnostics
are compared with these frozen references. Report provenance distinguishes reuse from fresh computation.
