# Local planning whitelist

The Local Mini-Planner is deny-by-default. Its rules live in
`config/task_whitelist.yaml`, so adding or disabling a reviewed task type does
not require a code change.

Each task supplied to the adaptive runtime must include:

- `task_type`: a stable experiment/task label, such as `OPEN_SPECIFIC_APP`;
- the complete user goal;
- `key_variables`: values required by that task type.

Each whitelist entry has these fields:

- `task_type`: exact label used by the experiment or caller;
- `enabled`: whether the rule may be used;
- `required_parameters`: keys that must be present and non-empty in
  `TaskState.key_variables`;
- `goal_patterns`: regular expressions matched with `fullmatch` against the
  complete normalized goal. Matching a subcommand is intentionally not enough;
- `allowed_actions`: the maximum action vocabulary exposed to Qwen3-4B;
- `max_risk_level`: the largest risk class the local plan may propose. The
  Safety Manager still evaluates every concrete action.
- `allow_compound_goal`: defaults to `false`. When false, conjunctions such as
  `and`, `then`, `并且`, and `然后` are rejected so a broad regular expression
  cannot accidentally authorize an appended operation. Set it to true only for
  a task type whose complete compound workflow has been reviewed.

Example:

```yaml
version: 1
tasks:
  - task_type: OPEN_SPECIFIC_APP
    enabled: true
    required_parameters: [app_name]
    goal_patterns:
      - "(?:open|launch)\\s+.+"
    allowed_actions: [OPEN_APP, TAP, SWIPE, PRESS_BACK]
    max_risk_level: LOW
    allow_compound_goal: false
```

After editing the file, restart the process or call `TaskWhitelist.reload()`.
Malformed files, duplicate task types, missing parameters, and goals that do
not match a complete-goal pattern are rejected. Whitelist approval never
bypasses the action-level Safety Manager.
