# Changelog

This project follows Keep a Changelog and Semantic Versioning.

## [Unreleased]

### Added

- **What a node requires** — `requires: {min_up: [{physical: [A, B], limit: 1}]}` on a node: it is down while fewer of these physical elements are up, such as power feeds. Static and time questions, health policies, limits, gates and campaigns all see it. See [what a node requires](docs/language.md#what-a-node-requires).
- **Announced outages** — `notice: 3` in an item of `outages` says how long before its start an outage is known, with its end. `TimedFault.known_from` tells a runner from when its forecasts may use both times, and a run records an `outage_notice` event. See [announced outages](docs/language.md#announced-outages).
- **Demand profiles** — use a piecewise-constant series for a demand scale, mean or spread. Use `redraw` for correlated changes within a run and `at` for a static slice. Model exposes lazy run and gate boundaries and checks reported delivery rates against the trajectory. Time questions with changing demand on `centralized_te` use `traffic_matrix: measured`, and `forwarding.from` requires the same effective offers at both times. See [demand profiles](docs/language.md#demand-profiles).
- **Uncertain demand** — a demand's `scale` can be `{mean, distribution: lognormal, sigma}`. A placement with `iterations` and `seed` draws it once for each record that states it, together with the failures, and each draw is a case. `Request.case_amounts` gives the offers of a case, and `Request.offer_range` the smallest and largest offer of each demand over all cases. See [uncertain demand](docs/language.md#uncertain-demand).
- **Uncertain demand in time** — `loss_over_time` with `iterations` and `seed` draws the demand once per run, together with the failures. `Request.run_amounts` gives the opening offers of a run, the answer keeps `demand_factors` for each run, and `attach` refuses a run that offered another demand. `Answer.lost_by("attrs.class")` adds up the losses of each run by any field of the demands. See [uncertain demand](docs/language.md#uncertain-demand).
- **The demand the paths were laid for** — `traffic_matrix: forecast` or `measured`, and `headroom` with `forecast`, on a `centralized_te` forwarding or mesh. Drawn demand over `centralized_te` needs the first.
- **`max_loss_ratio`** bounds the lost share of the offered traffic in each case. There is no default limit.
- **`max_excused`** bounds the traffic of ends that are down, as one number or a list by class. Such traffic is not offered, so `max_loss: 0` alone lets maintenance go on while the servers of a class are down.
- **Failure rate per length** — `time_to_failure: {rate: {events, length, duration}}` on a physical element, instead of `mean`. The element's own length gives its mean time to failure. See [failure rates and availability](docs/language.md#failure-rates-and-availability).
- **`probability: steady_state`** in a failure set gives each element the share of time it spends in repair, from its mean time to failure and mean time to repair. Sets that a mode draws together are refused if they count one failure twice. `failure_policy` reports the values in `PolicySet.chances`.
- **Health policies** — a new section `health` says what must be up (`min_up`) or pass traffic (`min_passing`) in each selected node, link or domain, and which drains automation applies when it is not: `for`, `phases`, `hold`, `counts`, `respect_limits` and `order`. Time questions read all policies. See [health policies](docs/language.md#health-policies).
- **Limits on unavailable elements** — `max_unavailable: {nodes, links, domains, counts}` on a domain, as a number or a share. It limits the sets of tasks of static questions, and gives time questions one limit for all plans, failures and automation. See [limits](docs/language.md#limits-on-unavailable-elements).
- **Phases of maintenance** — `phases` of a plan is a list of `{after, drain}` or `{after, effect: down}`, so work can drain an element, take it down and drain it again. `windows` take a `period`.
- **Plans as ordinary records** — a record of `maintenance` takes `attrs`, `count` and `expand`, and rules can select plans and set their fields. A question names a whole family of expanded plans by its name.
- **Work on physical elements** — `select: {physical: ...}` in a plan. A task on a cable or a site drains the nodes and links that would be down with it, and `effect: down` takes the element down with all consequences. Tasks under way at once act together, on drains and on limits: work on both cables of a link takes the link. A domain that contains physical elements can be selected too.
- **Static questions over plans of several phases** ask about every effect a task has: `soft`, `hard` and `down` are states of their own, named at the end of the task's identity. `PlanState.down` holds the causes of the tasks that are down.
- **What automation and work did in each run** — `TimeRunResult.health` gives the intervals in which each group was broken and drained, and `TimeRunResult.tasks` counts the tasks of each plan that were done, not started and not finished, with the end of the last. `attach` and the reader of answers documents check both against the events. A task under way at the end of coverage needs its `task_still_running` there. New events: `health_broken`, `health_restored`, `health_wait`, `health_phase`, `health_end`, `task_phase` and `task_return`. New status `disputed` for a run stopped by competing work that `order` does not rank. See [time answers](docs/results.md#time-answers).
- **`finish_by`** on `loss_over_time` is the deadline of its maintenance and campaigns. `Answer.maintenance_finish()` gives the share of runs in which all work met it and the runs left unfinished, and the answers document keeps both.
- `TimeCaseResolver.broken`, `usage` and `touched` give a runner the broken bounds of each group, the use of each limit and the groups a task takes members of, together with the failures and the tasks under way. New public records: `HealthPolicy`, `HealthGroup`, `Breach`, `Limit`, `Phase` and `Window`.
- **Campaigns** — a new section `campaigns` takes a value, such as a software version, to elements in stages: named ones, the first by `order`, or random ones, as a number or a share, for each group of `per`. Health policies in `healthy` judge the elements with the new values, `done` and `hold` say when the next stage begins, `via` names the plans that do the work, and `rollback` takes the values back. `loss_over_time` takes `campaigns`. `Request.run_stages` gives the stages of a run. See [campaigns](docs/language.md#campaigns).
- **Capacity in campaigns** — `set: {capacity: 20}` takes links to another capacity. `TimeCaseResolver.resolve` takes `capacities`, those that links have now, and `EffectiveTimeCase.capacities` holds the ones that differ from the model. A question asked with `base=` reads them in its `network` and in what its failure sets match, while `weight_by` reads the capacities at the start, and `case_capacities` takes them as a third argument. A run is refused if the answer of its gate could depend on another field that its campaigns change, since the state does not hold it. See [capacity in a campaign](docs/language.md#capacity-in-a-campaign).
- **Failures that follow a value** — a failure set that matches a field set by campaigns fails elements only while they have the value. The `match` can stand at any depth of its selection. A set without `any` or `probability` is refused if more than one element can match in the run, and an element can match if the campaigns can give it all the matched values at one moment. Items of `outages` take `while: matches`, `after` and `time_to_repair`. `Request.run_value_faults` gives the failures of a run. See [failures that follow a value](docs/language.md#failures-that-follow-a-value).
- **Plans for campaigns** — a plan takes `require`, what must hold on its element before it starts, and `max_parallel`. Its `order`, like that of a health policy, takes `name` for the address, as stages do. A plan without `select` works on the elements of the campaigns that name it, and `phases: []` is work that takes nothing out of service.
- **Campaigns in the answers document** — a time run can state `campaigns`, with the stages of each and when it was sick, displaced, closed or finished and how many different targets were hurt, and `values`, with how many targets held each value over time and the most different values at once. The events name the targets that were hurt. The result states what each campaign sets, and the reader derives both rows from the events and refuses a value that no campaign gives and its target did not have at zero. See [campaigns in a time answer](docs/results.md#campaigns-in-a-time-answer).
- **Loads of a scale search** — `attach` and `Study.loads` take the loads of a `max_scale` answer at the scale that each case found, and its document keeps them in the `scopes` of the case.
- **Answers read with their model** — `read_answers` and `build_answers` take `model` and then refuse a document of
  another network, or one whose limits or fullest directions are not those of the model.
- **Units in force** — `model.units.effective_rate`, `effective_length` and `effective_time` give the stated unit or the
  default. `failure_pool(..., allow_empty=True)` gives no rows for a valid selection that finds nothing.
- **Queries for tools on top of Model** — `question_limits` lists the limits of a question, `planned_demands` its demand before its own `scale`, `value_sources` the failures by value for any elements and values, and `FailureEffects.shared` what fails together with some elements. `MODEL_SECTIONS` and `QUESTION_LIMITS` list sections and limits, `PolicySet.name` is the address of a set that a mode names, and `version_mismatch` compares an installed optional package with the bounds that another one writes. `Table.row` and `Table.value` read one row and one value, `links.reference` names a link as answers do, `open_capacities` gives the capacity that a case leaves in each direction, `Study.search` how a scale was found, `flow_excused` whether a case releases a flow, `Request.scope_keys` and `RoutingDomain.row` name the scopes and domains of a request, and `model_number` and `number_text` read and write exact numbers. See [results](docs/results.md).
- **Answers documents** keep `drawn_scales`, each case's `demand_factors`, `loss_bounds`, the `health`, `tasks` and `campaigns` of a time run, and its `outage_notice` events.

### Changed

- **Limits by class** — `max_loss`, `max_loss_ratio`, `max_excused` and `max_delay` take a number or a list of `{demands, limit}`, where `demands` is any selection. The map from an address is gone: write `max_loss: [{demands: gold, limit: 0}]` for `max_loss: {gold: 0}`. `Request.max_loss` and `Request.delay_bounds` hold `DemandBound` records, which replace `DelayBound`, and `Violation.key` is the place of the limit in the list, which replaces `Violation.demands`.
- **BREAKING: one version of answers documents** — every document is `netlab-answers/7`, and `read_answers` and `build_answers` refuse the versions 2 to 6 of earlier releases. Compute the answers again. `cause_weights` of a static case and `loss` of a load series are required: `null` says that the loss was not recorded, and an empty list that nothing was lost. A row of a placement also has `offered_units`, what the case still offers of its request. The pairs of a replay have `destinations` in place of `targets`, and `most_loaded_wires` has `configured` in place of `capacity`.
- **BREAKING: `Cases.causes` and `Cases.traces` hold the picks themselves**, with their effect and the kind and row of their element, in place of `cause_rows` and `trace_rows`. `cause_labels(model, causes)` gives the pairs of names that they held before. `Picked` is the type of a pick.
- **BREAKING: `case_capacities(model, network, circuits, capacities)`** takes the model and its network instead of a request, so it also reads `resolved_network(model)`. Each capacity is a pair, from the two ends of the link, also where both are equal.
- **BREAKING: the refusal rule `release-1` is `not-implemented`.** It says that the language gives a rule for the answer and this version does not implement it.
- `ForwardingModel.options` has the default of every field that the routing reads and the forwarding does not write.
- **BREAKING: plans of maintenance** — write `phases: [{drain: hard}]` for `drain: hard`, and `gate: [operating]` for `gate: operating`. A gate can also name health policies. `limits` of a plan is gone: write `max_unavailable` on a domain that contains the elements, for example `west: {nodes: {nodes: '**', match: {attrs.site: west}}, max_unavailable: {nodes: 1}}` for one task per site. Such a limit holds for all plans together.

- **BREAKING: `mitigation_time` is gone.** Write a health policy: `{nodes: '**', require: {min_passing: 100%}, for: 300, phases: [{drain: hard}]}` for `mitigation_time: 300`. It drains whatever stops passing traffic, down or dropping.

- **BREAKING: time requests** — `TimeRequest` has `health`, `groups` and `limits`, `TimedTask` has `phases` instead of `drain` and `actions`, `TimedPlan` has `gate_policies` and no `limits`, and its windows are `Window` records. `TimeCaseResolver.resolve` takes tasks and drained groups in pairs with the position of their phase; `mitigations` and `mitigation_time` are gone. `TimedTask.rank` holds `None` where an element does not state a field, and equal or missing ranks are no longer refused before the run.

- **BREAKING: waits and events of time answers** — a wait for `limits` names the domain, the kind, the limit and the use. Each entry of a gate reason needs `at`, the instant of the state that was asked, and `gate_reason` refuses one without it. The events `mitigation_start` and `mitigation_end` are gone: use `health_phase` and `health_end`. A time answer to a question with maintenance needs its `tasks`, and one with health policies its `health`. Saved answers with the earlier waits or events do not read.

- **BREAKING: draws of a gate** — a question asked with `ask(..., base=)` draws its failures and demand from streams of its own. With the seed of the time question it used to draw what the run itself drew, so work was admitted with knowledge of the run's failures and traffic. Questions asked without a base keep their draws.

- In saved models only these places differ: the new tables `health` and `campaigns`, the empty columns `require` and `max_parallel` of plans, `written` of failure sets, `_followed_demands` of the model (the demand selections of questions that read a field campaigns change), the column `max_unavailable` of domains, `phases` in place of `drain` and `limits` of plans, and the removed `mitigation_time`.

- `model.failures.column("probability")` is a `ValueColumn`, as `any` already was, since the field also takes a word. In saved models only this column and the new `chances` of failure sets differ.

- **Random failures in time draw other histories for the same seed**, once. Times to failure and times to repair now have separate random streams, so changing the repair law of an element no longer moves its later failures. The cases drawn from `failures` and the demand draws are unchanged.

### Fixed

- **The fullest direction of a case** — `attach` took the direction that `max_utilization` judges as the solver stated it. A solver that left it out, or stated another load, got the verdict `held` where its own loads broke the limit. `attach` now compares the direction with the loads and the capacities of the case, and refuses one that disagrees. A document keeps the limit as `max_utilization` and each case's direction as `fullest`, and reading it checks that the violations follow from them.
- **Limits in answers documents** — `read_answers` and `build_answers` accepted a broken limit with a loss that the case did not have, if its `demands` named no demand of the answer, and a `key` that was not the place of a limit in its list. A limit is now named only by its place, `loss_bounds` is written for every loss limit, and the broken limits must be those that the measured losses give.
- **Counts in answers documents** — `read_answers` and `build_answers` compared the delivered units of a static answer with its rows, and few other counts. They now refuse any request, offer, admission, delivery, loss, shortfall, account or load that the other counts of its case contradict, by demand, row, scope, tunnel, source, pair and probe. They also refuse a fullest direction without a load in a case that carries traffic.
- `load_model` refuses an archive whose `statement` or `view_digest` is not that of the model in it. It checked neither.
- `attach` refuses an `outage_start` or `outage_end` of a time run that no outage of the question has, by cause, interval and instant. A solver can name a wire with or without its `ends`: the answer keeps `ends` only where a link has several wires. Reading an answers document checks that such an event is at the start or end of its interval.
- **Random failures stated only by a rule** — `rules: [{questions: q, set: {random_failures: {links: '**'}}}]` had no effect if no question of the model stated `random_failures` itself. The run then had no random failures. They now run as if the question stated them.
- **Groups that fail through a member** — with `expand_groups: true`, a failure domain that failed through one of its members left up what lies in the domains it holds, and deeper in the domains it names, so the loss could be too small. It now fails with all it contains, exactly as when a set selects it, in static and time questions. A domain that a failure domain holds now fails it too, as one that it names did. What lies inside a physical object of the domain counts as well: if a domain names conduit `P` and another names cable `P/c`, the failure of the first now fails the second. Earlier answers with `expand_groups` can change if a failure domain contains other domains or physical objects with others inside.
- **Weight of a recorded table's case** — a question that replays one recorded table without `failures` now has `cause_weights` too: the whole weight without a cause.
- **Load series without loss** — `project_answers` writes a load series with `loss=None` in documents of version 4 and later too, as `"loss": null`: beside static answers, tunnel runs and series with loss. A missing field is still refused there. NetLab-Model 0.4.1 rejected a load series without loss in documents requiring version 4 or later. A recorded table without `failures` could still accompany that series in version 3. NetLab-Model 0.4.1 cannot read the null. See [the versions](docs/results.md#answers-documents).

## [0.4.1] - 2026-12-23

### Added

- `FailureEffects` resolves individual answer causes and lists possible causes of a study with the same action, including directional and partial capacity losses. See [results](docs/results.md#the-action-of-one-failure-cause).
- `build_session()` reuses compact JSON for unchanged sections and checks recipe builds against a fresh assembly. Set `NETLAB_CHECK_EVERY_BUILD=1` for every build.
- **Weight of each failure combination** — a static case lists the exact weight of every combination of causes behind it in `cause_weights`. The only exception is the case of a question that replays one recorded table without `failures`. Answers with weights are written as `netlab-answers/6`, which NetLab-Model 0.4.0 cannot open. Versions 2 to 5 remain readable. See [results](docs/results.md).
- `Request.for_case(study, case)` keeps one static case and its healthy control, so a placement can be measured again exactly. `project_placement_case` projects one case for comparison.
- `Cost.parts` divides cost and power into platforms, the optics of each link and each physical element.

### Fixed

- Invalid blueprint references in unused definitions report their location and preserve other diagnostics.

## [0.4.0] - 2026-12-23

### Added

- `Model.warnings` reports selected link ends left without a pair by shared variables.
- Static `routing: open_r` gives the solver symmetric link costs, including soft drains at
  the two ends. The final link accounts for a drained receiver once. A one-way `down`
  removes the link from recomputed routes in both directions. Zero capacity in either
  direction excludes the link from the initial routes too. A `drop` keeps the routes.
  Mesh-only placement over Open/R follows the same adjacency and cost rules.
- Time questions accept `routing: open_r` and `igp: open_r` under BGP, with domain timers
  for discovery, liveness, flaps, publication, calculation and removal. They require a solver with Open/R support.
- **Tunnels in time questions** — A `loss_over_time` question can use the `centralized_te` meshes of a domain.
  Write `controller_delay` on the domain, `controller_period` if it is not 30 s, and `controller_phase` on the
  question for the time to the controller's first read: `worst`, the default, is a whole period, `mean` half a
  period, and a number that time. `ask` gives the solver `Request.controller`, and each run records the values it
  used and, as `mode`, how the phase was chosen.
  Answers with tunnels are `netlab-answers/5`, with the events `tunnel_down` and `tunnels_installed`.
- `Model.question_studies` gives the failure rows each question selects before cases are generated.
- `bind_sections` binds variables in model fragments before all referenced objects exist. Tools can check variable names with `valid_name`.

- **Compact model documents** — `write_model(model, compact=True)` writes JSON for machine use and preserves numeric map keys and wide integers.

### Changed

- **Saved models** — **BREAKING** `load_model` refuses an archive that `save_model` of an earlier release wrote.
  Build the model from its source again. Answers documents of versions 2 to 4 remain readable.
- Physical places and lines with numeric attributes, such as coordinates, are read in runs like those with text.
  Lines that end at a place with attributes are too. A geography of 85,222 places with coordinates and 86,879
  lines is read in 4.3 s, before in 14.4 s. The model and its digests stay the same.
- **Weight vectors** — **BREAKING** With `edge_weights`, a router with no entry in the vector now splits equally over
  its next hops. A router with entries needs one for every next hop, `value: 0` included, and a missing entry refuses
  the question with the router, the link and the case. Before, a missing entry meant weight 0 and the traffic was lost
  without a message. `ask` checks the supports of `pinned` routes, and the solver the shortest paths.
- For `loss_over_time`, `ask` reports an unsupported domain or mesh routing mode before
  asking for controller or detection times. This includes the domain beneath a mesh-only demand.
- **Repair at a tunnel head** — `local_repair` now covers a failed first link of an LSP, and `switchover` only a
  failure further along. This changes the static answer for a head with `local_repair: true` and
  `switchover: false`. A head splits 40 over two LSPs and the first link of one fails: 20 of 40 were delivered,
  now 40 of 40. With `local_repair: false` and `switchover: true` the change goes the other way, from 40 to 20.
- **Large JSON models** — `read_document` reads a large compact JSON document as fast as `read_model`
  reads the same file. The model, its places and its refusals are the same.

### Fixed

- **Weight vectors** — Document router-local splits. A downstream row of zero weights causes loss at that router with `admission: none` and limits the offer admitted with `admission: controlled`.

- **Compact Unicode strings** — the writer escapes characters that YAML would fold or refuse, preserving keys and values through both readers.

## [0.3.3] - 2026-12-22

### Added

- **BGP** — A domain can write `routing: bgp`, with `asn` on its nodes, `decision_delay`, and
  `igp: shortest_paths` for the links inside an AS. `ask` derives the sessions of a `loss_over_time`
  question and gives them to the solver as `Request.bgp`. A static question that would compute BGP is
  refused. Under `bgp`, `drain: {soft: {as_path_prepend: N}}` drains a node or link by a longer AS path.
  With an IGP, also specify a metric increase. An internal link drain changes only that metric.

### Changed

- **Silent failures** — An element without `mitigation_time` now counts as `never`: nobody reacts to its
  `drop`. `ask` used to refuse such a question with `missing-fact`.

## [0.3.2] - 2026-12-22

### Added

- **Time loss series** — `LoadSeries.loss` records loss rates by interface or router, cause and
  priority in `netlab-answers/4`. Versions 2 and 3 remain readable.
- **Build row limit** — A build that would make more than 10,000,000 rows in a table, a relation or a
  selection is refused with rule `too-large` before the rows are made. Pass `max_rows` to
  `read_model`, `build_model`, `read_results` or `build_results` to change the limit. `with_vars` and
  `with_seed` keep it.

### Changed

- **Question edits** — `Model.with_seed` and `Model.with_vars` reuse the built network when they
  change only a directly written question seed or grid resolution in a simple document.
  Models that support these edits keep their parsed declarations. Large models with `vars`
  therefore use more memory, and `write_model` can be slower.
- **Model records** — Mappings in model-owned records, including records in loaded archives,
  are read-only. To edit declarations, change the plain data from `model_document(model)` and
  build a model from it. To change only a returned record for a script's own use, copy that mapping first.
- **Weighted failure draws** — `ask` builds drawn studies with fewer temporary objects while
  preserving the selected cases and their order.

## [0.3.1] - 2026-12-22

### Added

- **Load series** — A time study can hold the load and capacity of selected link directions over
  every covered moment of its runs. `RequestNetwork.bind_loads` resolves the selection to
  directions. `attach` and `project_answers` check the series that a solver returns, and
  `Answer.load_size_limit` says when it dropped them because of their size.
- **Answers documents** — A document with at least one load series is `netlab-answers/3`. Other
  documents stay `netlab-answers/2`. `read_answers` and `build_answers` read both versions.

### Changed

- **Physical model** — Preparing lists of physical segments avoids repeated work while preserving
  the order of the segments, derived ends and lengths, and validation diagnostics.
- **Repeated studies** — `Model.with_seed` reuses the source it has already read when replacing
  a question's seed.

### Fixed

- When reading an answers document, release references to discarded validation errors on both
  success and failure.
- Constant failure and repair durations retain their exact model values, including in processes
  with sampled durations. Faults start strictly before the horizon, and a repair that reaches it
  ends the process for that run. Rerunning a model with a positive constant duration can change
  its event times and time-study results, even with the same seed.
- Report an undefined named value in any model unit at its source when reading or building the model.
  Refuse saved models that still contain an unresolved unit.
- **Questions** — Refuse demand selections supplied by rules that expand to no demand leaves.
  Refuse saved models with a stated question demand selection that has no leaves.
- **Physical model** — Require each item in a physical `segments` list to name one distinct
  carrier, including lists set by rules. Report empty or multiple matches at the offending item.

## [0.3.0] - 2026-12-13

NetLab-Model reads and checks network models, prepares questions for NetGraph and NetLab-Sim,
and checks their answers. Reading a model, inspecting it and calculating equipment costs require
no solver. Start with the [single link cut](README.md#check-a-single-link-cut).

### Added

- **Model files** — Read one YAML model with `read_model` or build it from Python records with
  `build_model`. Libraries supply blueprints, components and named values. `write_model` produces
  one self-contained YAML document. YAML input and output require PyYAML with libyaml.
- **Embedded models** — Use `read_document(source, name=...)` on captured bytes or text. Pass a
  `Document` or one of its parts to `build_model` to keep the original file locations.
- **Repeated structure** — Use `count`, `expand`, keyed members and blueprint parameters to describe
  families. Define shared values in `vars`, read them with `$name` and vary them with `Model.with_vars`.
- **Selections and rules** — Select elements by address or condition. Rules can set facts, including
  facts read by other selections. Conflicting assignments and dependency cycles identify their sources.
- **Inspection** — Read declared and effective values, relations and source locations from read-only
  tables. `model_document` returns the composed declarations. `Model.vars`, `Model.sources`,
  `Model.places` and `Results.sources` expose values and their origins.
- **Comparison and storage** — Compare declarations with `==` and the network and domains with
  `view_digest`. Save prepared models with `save_model` and restore them with `load_model`.
  Rebuild a cache from its source if its package version or schema differs.
- **Links and carriers** — Set capacity and metric by sending end. Group wires under link holders,
  locate devices in physical places and model shared failure risks through segments, carriers and circuits.
- **Propagation delay** — Give a link or physical element a measured `delay`, or derive one-way delay
  from physical lengths and `delay_per_length`. Solver requests expose missing facts by direction.
- **Equipment** — Read platforms and optics with `installed_equipment`. Use `model_cost` for equipment
  and physical prices, typical power and maximum power. Optics at devices without platforms appear separately.
- **Routing** — Assign forwarding and admission to routing domains and meshes. Model shortest paths,
  centralized traffic engineering, pinned routes, WCMP, transit, local repair and tunnel switchover.
- **Demands** — Pair endpoints or pool them, group leaves by a field and set priorities and scales
  on demands or demand sets. Read declared, resolved and discarded traffic separately.
- **Exclusions** — Combine `exclude` on demands, sets and rules to keep traffic off nodes, links and
  sending directions. A `max_flow` exclusion applies to every pair and case. Computed WCMP and time
  questions refuse restricted demands.
- **Failures** — Model outages and traffic drops with failure sets and weighted policies. Inspect pools
  with `failure_pool` and modes with `failure_policy`. Enumerate exact outcomes or draw cases with
  `iterations` and `seed`. Use `Model.with_seed` to repeat a study with a different seed.
- **Maintenance** — Apply soft or hard drains. Evaluate each task alone or enumerate plan states
  subject to per-group limits. Time questions can schedule tasks with durations, windows, ranks and gates.
- **Maintenance gates** — Reading or building a model rejects an empty `max_loss` or `max_delay`
  map on a question named by a maintenance gate. Each map must contain at least one limit.
  Zero is a valid limit.
- **Static questions** — Use `placement`, `max_flow` and `max_scale` for delivery, capacity between
  endpoint groups and the largest fitting demand multiplier. Run them with `ngraph run` or
  `ngraph.frontend.run`. Set worker counts and optional outputs at run time.
- **Precision** — Choose a fixed rate quantum or let NetGraph select it. Capacity rounds down and
  a positive capacity below one quantum is refused. The scaled demand rounds up once before splitting.
- **Maximum scale** — State a required step `resolution` and an optional ceiling `up_to`.
  Each eligible case contributes its largest fitting multiple unless it is unbounded.
  A placement that reads a scale answer uses the search quantum.
- **Placement bounds** — Check loss, utilization and one-way delay with `max_loss`, `max_utilization`,
  `max_delay` and `delay_percentile`. Read the verdict and each violation. A failed eligible case
  raises `BoundRefused` when a verdict or maximum scale is required.
- **Replay** — Use `forwarding.from` to install a placement before applying failures, or name
  recorded forwarding tables. Read separate captures with `read_results` or `build_results`.
  NetGraph replays the checked walks. `forwarding_records` exports the replayed captures.
- **Time questions** — Use `loss_over_time` with NetLab-Sim for fixed outages, random failure processes
  and timed maintenance. Set `quiet_time` to specify the event-free interval needed for convergence.
  Read loss, downtime, peak load, events and forwarding captures by run.
- **Python solver interface** — Inspect references with `question_dependencies` and order prerequisites
  with `question_order`. Use `ask` to build a `Request` and `attach` to check a solver's `Result`.
  Pass a time run's state with `base=` to evaluate a static gate question.
- **Study readings** — Read per-demand and per-leaf delivery, excused traffic, path and capacity
  losses, directional loads, flow pairs and optional outputs by case. Solver failures carry typed diagnostics.
- **Answers documents** — Export attached answers with `project_answers` and validate
  `netlab-answers/2` documents with `read_answers` or `build_answers`. Use `project_study` for the plan state,
  causes and consequences of a static study asked without `base`. It returns those records without the readings.
- **Diagnostics** — `Refused` identifies model errors and their locations. `MissingInput` names
  inputs the caller must provide. Both preserve structured diagnostics across Python workers.
