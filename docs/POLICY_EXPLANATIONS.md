# Policy explanations (receipt text in `turnike-policy.yml`)

Every rule in `turnike-policy.yml` (hard and model) may carry the text the MR receipt and the Pages
console show when it fires. The fields are optional and never change a decision.

```yaml
hard_rules:
  - id: test_weakening_escalate
    when: "action.kind in ['skip_test', 'test_change', 'delete']"
    decision: ESCALATE
    title: test-weakening                  # <=60 chars: letters, digits, space, _ . : -
    reason: "The step skips, changes or deletes tests or files."   # what was detected, one sentence
    headline: "This step would skip, change or delete a test or a file."  # after the decision badge
    advice:                                # 1-3 checklist items for the reviewer
      - "Check whether the test or file really is the cause of the failure."
      - "It is: apply the step yourself. It is not: fix the code and run the flow again."

# Text for decisions no rule made: allow_min (below the confidence threshold) and
# escalate_default (the autonomy level holds every non-note step for a person).
explanations:
  allow_min:
    headline: "The model was not confident enough to let this through on its own."
```

- **Headline:** the renderer adds the lead itself ("Stopped.", "Stopped at the entry gate.",
  "Held for a person."). If a headline starts with one of these leads, the lead is dropped. A rule
  without a headline uses the catalog headline (built-in rules) or its own `reason`.
- **Plain text only** (checked when the policy loads): one line, no backticks, no HTML tags or
  entities, no links (Markdown or `://`), no `@`-mentions, no leading `/`; title only letters, digits,
  spaces and `_ . : -`. A field that breaks this is dropped (the fallback below is used), a warning goes
  to stderr and `policy-lint` fails; it never stops the policy from loading or changes a decision.
  Renderers escape and defuse the text again (HTML escaping, zero-width space before a leading `/`
  and after every `@`).
- **Fallbacks, per field:** policy text, then the built-in catalog in `gate/explain.py` (the texts
  receipts showed before this change), then generic text built from the rule itself:
  `Rule <id> fired: <when> → <decision>.` with the advice `Review rule <id> in turnike-policy.yml.`
  An unknown rule name never breaks a receipt.
- **Where it is stored:** `gate.policy.evaluate` resolves every fired rule to
  `{name, kind: hard|model|blast|threshold|verify, decision, title, reason, advice, headline, source:
  policy|catalog|generic, when, reads}` and stores the list on the DecisionRecord (`explanations`).
  Renderers read that list; records written before it existed are resolved when exported. The
  post-execution stage resolves its fired `verify.rules` the same way, with kind `verify`
  (docs/VERIFY_STAGE.md).
- **Receipt size:** at most 3 fired rules are listed (hard rules, then model rules, then the
  blast-radius rule), followed by "+N more rules in the audit record". The exported JSON keeps all.

Check a policy before it reaches a receipt:

```
python -m gate policy-lint --policy turnike-policy.yml [--strict]
```

It loads the file as the gate does, lists receipt text the gate would drop, and prints every rule
with the source of its text (`policy`, `catalog` or `generic`) per field. Exit 0 valid, 1 invalid
policy or invalid receipt text, 2 with `--strict` when a rule is not fully explained by the policy.
The rules of the `verify:` section are listed after the entry/exit rules, as kind `verify`, and `--strict`
holds them to the same standard.
