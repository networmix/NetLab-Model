# Changelog

This project follows Keep a Changelog and Semantic Versioning.

## [0.3.0] - 2026-12-13

### Added
- **Propagation delay:** State measured `delay` on physical elements and links, or derive it from length and
  `delay_per_length`. Solver requests carry exact times by sending end and diagnostics for directions that
  cannot be timed.
- **Path exclusions:** `exclude` on demands and demand sets keeps their paths off named nodes, links and
  directions, combining all contributions after rules. A `max_flow` question can exclude elements in every case.
  Recorded tables are checked on reachable positive hops. Computed WCMP and time questions refuse restricted demands.
- **Placement bounds:** Use `max_delay` and `delay_percentile` to judge how much of a demand's offered volume
  arrives on time. Answers keep the counts by case and group when the solver supplies them.
- **Reading a tool's own files:** `read_document(source, *, name)` reads the bytes or text of any YAML input a tool
  captured under the model's reading rules into a `Document`: its plain data, the place of every value, named
  `name`, and any part as a document of its own. `build_model` takes a `Document` as the model, so a model written
  inside a recipe is refused at that file's lines, and the model keeps the bytes as its source.
- **Reading a model:** `model_document(model)` returns the composed declarations as new plain maps, lists and
  scalars, in the order and with the values `write_model` writes. `Model.vars` gives the top-level named values,
  `Model.sources` and `Results.sources` the inputs read (`Source`), and `Model.places` every place the model records.
  `failure_policy(model, name)` returns a policy's resolved modes (`PolicyMode`, `PolicySet`) with exact weights and
  amounts. `address_order`, `task_order` and `routing_mask` give the module's address order, maintenance task order
  and routing-domain mask.
- **Settled runs:** `quiet_time` on a `loss_over_time` question states how long a run stays without events, within
  its coverage, before it counts as converged. Omitted, it is 0; one at or beyond the horizon is refused. The request carries it as `TimeRequest.quiet_time`.
- **Gates on a run's state:** `ask(model, name, base=state)` asks a static question on the `EffectiveTimeCase` of a
  time run. Its failures are resolved together with the state's causes, and its cases are numbered by their
  causes, with case 0 the state alone. A gate member that writes `maintenance`, `forwarding.from` or `scale` from
  another question is refused with its gate.
- **Seeds:** `model.with_seed(question, seed)` returns a model whose drawn question draws with `seed`, written where
  the question's seed is written. Drawn time studies in answers documents state their `seed` and `iterations`.
- **Failures:** `failure_pool(model, selection)` returns the rows a failure set would take without adding a
  record to the model.
- **Study facts:** `project_study(study)` writes an attached static study's plan state, drains and cases by address,
  as an answers document does but without readings, for static questions asked without `base`, with or without
  solver evidence.
- **Answers documents:** Export attached static and time answers with `project_answers`. Read and check the
  exact, versioned `netlab-answers/2` document with `read_answers` or `build_answers`. Placement cases and gate
  refusals have no priority certificates. A placement row's `cost_distribution` counts delivered units by the cost of the path taken.
- **Time questions:** `loss_over_time` binds timed failure and maintenance studies in seconds or milliseconds
  for NetLab-Sim. The module draws independent failure processes by occurrence and resolves active faults and
  drains without simulating traffic. `read_results` and `build_results` read time tables keyed by run.
  A simulator can return these tables as typed studies through the ordinary `Result` and `attach` interface.
  Time answers keep amounts and offsets exact with integers and fractions.
- **Question order**: `question_order` returns selected questions and their prerequisites in run order.
- **Tunnel meshes**: Write `switchover` on a node to state whether it moves traffic off a failed LSP at the
  tunnel head. Solver requests carry it as `RequestNetwork.node_switchover`.

### Changed
- **Large networks** with repeated physical records load and write faster. Their columns share source paths
  while retaining each value's location.
- **Model building** is faster on large physical networks with rules. Models share read-only data safely.
  Declarations that cannot be written at one key path are refused when the model is built or read.
- **BREAKING — Largest scale:** a `max_scale` question states `resolution`, the step of its factors, and may state
  `up_to`, the largest factor to try, a whole multiple of `resolution`. The answer is the largest fitting multiple.
  A question asked without `resolution` is refused at the question. A solver's factors must lie on that grid.
  `SearchSettings` and `StaticEvidence.search` are gone; the stop reasons `tolerance` and `scale_bound` are now
  `resolution` and `up_to`, and `bracket_limit`, `bisect_limit`, `nothing_offered`, `unit_resolution` and
  `loss_iteration` are removed. Every case that did not fail gives its `ScaleSearch` in `evidence`; `attach`
  refuses a case without one, naming it. Every probe lies on the grid and gives the evidence of its outcome; its
  outcome agrees with its totals, which ask exactly the units the case asks at its scale, after splitting the rounded
  offers and omitting discarded and excused shares. Probes with the same offers agree, and none fits or fails to fit
  at or above one that cannot be offered, which names the case's quantum. `ScaleSearch` states the solver's `bound`, above which no multiple fits (`None`
  when `up_to` or an offer range limits the search), and `attach` accepts a factor only if every multiple above it,
  up to that bound or `up_to`, was probed and does not fit, has the offers of such a probe above it, or cannot be
  offered. The stop reason names what settles the next multiple: `up_to`, `resolution` or `offer_range`. A case in
  which every multiple fits states stop `unbounded` and takes no part in the least factor. A case is unbounded only
  when every positive-rate share is discarded or excused. Otherwise the counted demand eventually exceeds any finite
  capacity. A question none of whose cases is limited, without
  `up_to`, is refused at the question. `attach`, `project_answers` and `build_answers` run one check of the
  search; a detached document, read without its model, is checked for what its own fields show. A search that could not finish fails its
  case with `ForwardingFailure` kind `search`. A failed eligible case raises `BoundRefused` and publishes no
  largest scale. An answer given with `answers=` is refused at the reading question's `scale` when it was searched
  on another grid. A `scale` of another shape is refused with rule `type`, as any field's value is.
- **BREAKING — Seeds:** `ask` takes no `seed` and `TimedRun.process_faults(model, time)` takes none; a study draws
  with the seed its model writes. Use `model.with_seed(question, seed)` for another draw. It changes only the
  seed: a seed whose value other fields also read, or a question or rule `set` written whole as a named value,
  is refused at its place.
- **BREAKING — Retired names:** a removed field, section, question type or old format is refused as any unknown field
  or value is, at its place, without naming a successor.
- **BREAKING — Reading files:** `read_document` takes the captured bytes or text and a `name`, not a path. Text
  that UTF-8 cannot encode is refused at its line and column, as its bytes would be.
- **BREAKING — Solver results:** a static result's `q` must equal a fixed `units.resolution` or the quantum of the
  scale answer it reads, and a units report must state the result's exact `q`. A replay whose recorded table
  offers at another quantum is refused naming that table. `ResultStudy` has no `cases`, `message` or
  `messages`: a case that is not `ok` carries one `ForwardingFailure` in `case_outputs.failures`, of its
  status's kind, with `in_source` `True` or `False`, and an `ok` case carries none. `ResultStudy.scale` is a
  sequence in case order, kept as the study's own tuple. A time run states its question's `quiet_time`.
- **BREAKING — Bases:** an `EffectiveTimeCase` keeps the `tasks` and `mitigations` it was resolved with, and `ask`
  refuses a base whose drains differ from their joint resolution. `TimedTask` and `TimedFault` carry the identity
  of the model that produced them in `model`; `TimeCaseResolver.resolve` and `ask` refuse a task, fault or
  mitigation of another model, or one made by hand, before reading its rows.
- **BREAKING — Time runs:** `TimedRun` and `TimeRequest` carry the identity of the model that produced them in
  `model`. `TimedRun.process_faults(model, time)` and `TimeRequest.detection_time`, `fib_update_time` and
  `spf_delay` refuse a run or time request of another model (a model with another seed included) or made by hand,
  before reading its rows; `TimeCaseResolver.validate` and `on_base` refuse faults of another model as `resolve` does.
  `TimeRequest.detection_time` is now read on a time request, not on the class. `attach` and `project_answers`
  refuse a request whose `time` or planned runs come from another model, naming the study and run.
- **BREAKING — Causes:** `TimeCaseResolver.mitigation_time(fault, index)` reads the monitor of a fault's cause and
  `on_base(base, faults)` resolves added faults on a base; both take faults, never bare causes, and refuse a fault
  of another model.
- **BREAKING — Row reads:** `Table.address`, a column's `decode` and `take`, a relation's `take`, `Study.loads` and
  `Study.load_rows` take whole row numbers within the table and refuse a truth value, a fractional number, text or
  a row outside the table, naming its position. Row numbers come in a stated order: a set, a map, text or an
  array of more than one dimension is refused. `Table.rows("AB")` reads one address, and `Table.rows` refuses a
  set or a map of addresses. `TimeStudy.value` checks
  its quantity and coordinates before the run's coverage.
- **BREAKING — Timers:** `TimeRequest.detection_time` is a static method; the module's own timer functions are gone.
- **Answers files:** `read_answers` refuses a repeated JSON member at that member's path.
- **Failure policies:** `failure_policy` gives each set's members as a new read-only array on each call.
- **Exports:** the package lists its names in `__all__`, each documented in the reference.
- **Recorded cases:** in `case.down` and the drain lists, an item written from the root (`/B`)
  now compares equal to the same item without the slash.
- **BREAKING — Solver requests:** `RequestDemands.exclude` and `FlowRequest.exclude` are required
  `ActionTargets` columns. Solver front ends must read them to honour path exclusions.
- Demand offers in replay pairs round up after scaling, matching placement and maximum-scale probes.
- **Bandwidth rounding:** **BREAKING** NetGraph rounds available bandwidth down in placement and recorded-table
  replay. At `q = 1`, a capacity of 2.5 gives 2 units instead of 3, which can change delivery, utilization and
  scale answers. NetGraph refuses a positive capacity below one quantum, including after a circuit cut.
  For example, 0.9 at `q = 1` refuses the question. Use a finer fixed resolution. `auto` can help with a coarse
  written resolution but does not adapt to a cut. With `auto`, lowering `precision` can choose a smaller quantum.
  Exact zero is allowed. Amounts that must fit, including minimum unreserved bandwidth, round up. Replay offers
  still round up after scaling.
- **Scale dependencies:** **BREAKING** A placement that reads a maximum-scale answer uses the search quantum as a
  fixed resolution. A different declared fixed resolution is refused. The dependent's units and precision follow the
  answer's quantum; it can miss its own precision target.
- **Physical relations:** Carry resolved segment lists and stated ends across physical relation levels while their inputs stay unchanged.
- **BREAKING — Recorded tables:** NetGraph replays every recorded-table question from the plan `ask` gives in
  `Request.replays` (`TableReplay`, `TableWalks`, `TableVisit`, `RecordedOffers`), also for `forwarding: {from: …}`
  over a recorded table. `compute` and the `module` solver are gone, rows of one priority that contend are shared
  rather than refused (`release-1`), and an answers document with `solver: module` is invalid. A solver answers
  inside `Request.answering()`, so `gate_refusal_reason` reads its refusal as one of `ask`.
- **BREAKING — Answers documents:** A static case and a time run's `case` write a source case the same way:
  `down` and `drop` as `{nodes, links, edges}`, `circuits`, and `causes` as `{failure, effect, element}` records
  with a typed element (`{node}`, `{link}`, `{link, from}`, `{physical}`, `{domain}`). A static case keeps each
  merged pick's effect. `down_nodes`, `down_links`, `down_edges`, `drop_nodes`, `drop_links`, `drop_edges`, the
  static `{policy, address}` cause and the time `target` key are gone. A time run's `case` gains its consequences,
  so time runs join static cases on them. A time case lists a pick repeated in one mode once, as a static case
  does. A run publishes the joint consequences of its study picks and the fixed outages active at zero, and lists
  the outages' picks among its causes, the control run included. Static and time cases match when the same picks
  are subject to the same group-expansion rules. The simulator reports a fixed outage at zero as an event. The
  module also includes its picks in the published source case. An
  `outage_start` or `outage_end` event requires its cause as `{cause: {failure, effect, element}, interval}`; a
  bare failure name, a bare record or a missing part is refused.
- **BREAKING — Time results:** The module writes a time run's case from the planned run. `TimeRunResult` has no
  `case`, `TimedFault.cause_records` is removed, and a `time_runs` entry with `case` is refused. `TimedRun` takes
  the published case as the keyword-only `source`; its positional fields are unchanged.
- **BREAKING — Equipment:** Negative component `capex`, `capex_per_length`, `power` and `power_max` are refused
  at the field when the model is read. Zero remains valid.
- **BREAKING — Gate evidence:** `gate_refusal_reason(question, error)` takes the gate question's address and a
  refusal raised by `ask` on its request, or a `BoundRefused` from attachment. A refusal before measurement records `places` in
  the model or the selected results table, instead of `q` and `cases`. Gate evidence identifies the question
  asked on the proposed state: `gate_violations` and `gate_refusal_reason` refuse an answer asked without a base
  or on another question, and `project_answers` refuses an answer asked on one. A base resolved on a model
  unequal to the one asked is refused.
- **BREAKING — YAML I/O:** Reading model, library and result files or writing models requires a `PyYAML` build
  with libyaml. YAML syntax refusals point into the source file and can use different messages. Written YAML can
  change the spelling of characters like `🌐`, the layout of long keys, and the wrapping of long quoted strings.
  Its UTF-8 bytes still define the answer document digest.
- **BREAKING — YAML syntax and text:** Follow libyaml for flow-map separators, tabs, document byte-order marks,
  and version directives. Use spaces after unquoted flow keys and do not write an omitted value as `{k:}`.
  A tab before a flow value and a byte-order mark after `---` are accepted. Tabs where block content expects
  indentation and unsupported version directives are refused. Write supplementary characters literally
  (JSON writers: `ensure_ascii=False`). Surrogate escapes in YAML and surrogate code points in producer text
  are refused. Loading a stored model with surrogate text also gives a refusal.
- **Answer document digests:** `write_model` caches the SHA-256 of the UTF-8 text it returns for later answers.
- **BREAKING — Drawn studies:** Upgrading can change the cases drawn with the same seed. Each draw uses a
  stream keyed by the seed and draw index. Exact studies are unchanged.
- **Model numbers:** Authored decimals are exact. A fixed resolution names the power of two equal to its binary64 value,
  and a float supplied separately to an API keeps its binary64 value.
- **Equipment:** `installed_equipment(model)` reads platforms and wire-end components, including default optics,
  without requiring prices or power data.
- **Answers documents:** Pool entrances require their destination tail, so one placement row can keep separate
  readings for pools over the same sources. Time attachment applies the export checks and reports invalid fields
  at attachment. Time events distinguish whole-wire tasks from directional tasks. Gate callbacks return typed
  evidence per blocking question, with case coordinates rather than display labels.
- **Scale and replay answers:** A search at its question's `up_to` reports `up_to` and keeps its probes without
  proof or certificate fields. Installing a recorded table through `forwarding.from` exports replay readings
  with NetGraph provenance.
- **Time answers**: `attach` keeps the measurements when static replay refuses a capture and reports replay's
  reason instead of publishing the table. Each measured peak direction must identify a sending end of one wire
  in the request and appear only once per peak.
- **Refusal locations**: Recorded replay, question addresses, maintenance references and bound refusals now
  point to the relevant YAML fields or declarations when available.
- **BREAKING — Named values**: Define shared values in `vars` and read them with `$name`. The writer keeps both the
  definitions and the reads. Use `model.with_vars(changes)` for a variant. YAML anchors and aliases are refused
  (`invalid-yaml`).
- **Refusals**: A named definition that reads a variable is refused (`invalid-var`). A member key, `expand` column
  or binding pattern named like a visible `vars` value is refused (`binding-conflict`).
- **Placement priorities:** implicit priorities share one priority but do not match a mesh selector for written
  priority 0. Conflicting admissions identify the supplying meshes or domain forwardings. A pooled demand
  without admission control requires a literal scale rather than a scale from a search.
- **BREAKING — Answer tables:** read delivery with `Study.leaves` and `Study.leaf_value` instead of `pair_value`.
  Delivery and load rows carry both model digests and their case context. Loads are exact in the model's traffic
  units and distinguish each domain forwarding, mesh and sending direction. Wire load is refused without packet
  and overhead facts. `ask` refuses a model that `write_model` cannot write.
  Hand-written `offers` rows count `expansion` in request-tree order, as `Study.leaves` does.
  `ReplayAmounts` keeps demand quantities and `admission`. Read per-leaf replay amounts with `leaf_value`.
- **Stored models:** rebuild saved model caches from source after upgrading. The answer digests are computed
  on demand and are not written into the cache.
- **BREAKING** Write bounds on placement questions using `max_loss` or `max_utilization`. A verdict lists every
  violation measured in a successful eligible case. A failed eligible case refuses the verdict with its diagnostic.
- **BREAKING** Snapshot questions are `placement`, `max_flow` or `max_scale`. All can name maintenance. Use `destination`
  for a capacity question's far end. Instead of `interaction`, write demand priorities for service order and
  `admission` on the mesh or the domain's forwarding.
  Capacity uses the model's declared metrics. A scale search with failures or
  maintenance reports the least eligible case factor in `Answer.scalar`, or no factor if one eligible case has none.
  Read the factor for an individual case with `Study.value("scale", case)`.
- **BREAKING** Use `forwarding: {from: <question>}` to install a placement on the target plan state's base before
  failures. The producer cannot name maintenance. Use `scale: <question>` to read a search answer. Placement amounts
  read `offered` instead of `asked`;
  study readings take a case index without a forwarding-state name.
- **BREAKING — Run controls**: Set `workers` at run time, alongside `outputs`.
  Instead of `details`, keep the specific readings `plan`, `by_tunnel`, `by_source` or `drops_by_edge`.
  Cost and network statistics are functions rather than question types.
- **BREAKING — Solver front ends:** `ResultStudy` requires `leaves` (the request's `Request.leaves`) and
  `leaf_amounts`, case × leaf counts of
  `offered`, `delivered`, `excused`, `lost_capacity` and `lost_path`. Failed cases carry zeros. Retained placement
  loads name every forwarding scope in `load_scopes`. The aggregate follows from the scope slices.
  `attach` refuses counts whose losses do not add up to `offered` minus `delivered` for computed placements,
  or `admitted` minus `delivered` for replays.
  Its `asked` is now `offered`, and `states` and `positions` are removed. Pass case factors as
  `ResultStudy.scale` instead of `Result.scalar`. Use `Request.scale` instead of `Request.alpha`. The request
  no longer has `interaction`, `outputs`, `workers` or `requirement`, and the answer no longer has `requirement`
  or `cost`. `CaseState` is gone, and `ForwardingFailure` replaces `StateFailure`. Its `in_source` flag
  identifies a failure when computing forwarding before evaluating it on the target case. `TunnelCount`
  and `TunnelEvaluation` are gone. Use the new
  `BoundRefused`, `Violation`, `Fullest` and `InstalledBefore` types for bound and forwarding data.


- **BREAKING — Recorded forwarding:** write `forwarding` as a list of rows and `next_hops` as a list of link
  references with optional integer weights. Bind with `model.digest` and compare tables by their rows.
  `table_fingerprint` is removed. Set `case.down`, `case.circuits` and `case.drain` for the capture and
  `offers` to preserve its injection. One table can replay through failures and drains. A list matches the
  routed condition of each case. Write `local_repair` on nodes where it changes delivery. A table question
  refuses `failure_states` and `admission` beside `table`. Replay reports `offered`,
  `delivered`, `dropped`, `lost_capacity`, `lost_path` and `excused`, plus `admitted` and `unadmitted`
  for controlled captures. `forwarding_records` takes study and case indices and optional `producer`.
  Local replay refuses same-priority rows needing joint sharing and identifies the contending rows.

- **BREAKING — Failures and maintenance:** set `effect: drop` to keep routing through a failure that discards
  traffic. Down is the default. Write a maintenance plan with `select`, `drain` and optional `limits`. Ask on
  its allowed states with `maintenance: [plan]` or on each task alone with `maintenance: {plan: {any: 1}}`.
  Hard-drained and dropped ends are not excused. Drawn cases always retain their first trace. Omit
  `failure_trace` and mode `attrs`. In solver requests, `Request.states` contains maintenance states and
  `RequestStudy.state` points to one. A soft node drain raises the node's outgoing directions and its own address
  (`PlanState.prefix_metric`, or `PlanState.last_resort.nodes` under `last_resort`); `Cases` has separate down and drop rows.
  An engine's `ResultStudy` must give `state`, the study's index into `Request.states`;
  `attach` refuses results whose studies do not match the request.
  Answers name each study's maintenance state (`Study.state`) and its drains (`Study.drained`).
  A drop of only some circuits of a link is refused.

- **BREAKING — Link directions:** write asymmetric `capacity` and `metric` by sending-node address.
  A zero capacity disables only that direction. Refer to a direction with `{link, from}` and name
  both ends for a record with multiple wires. In a failure set, write `{links: ..., from: ...}`.
  Routes and forwarding groups take the sender from the walk or the router. Write weights as
  `{router, link, value}`. The former `unidirectional`, link `direction`, and failure `edges`
  and `direction` fields are refused. A numeric match on capacity or metric cannot compare a
  value by direction. Study loads and result edges name the sending node. In Python, solver
  request capacities and metrics and solver result loads use paired columns `from_a` and
  `from_b`, in endpoint order.
- **BREAKING — Routing:** write forwarding and admission on the source's routing domain or its mesh. Presets and
  exchange policy are removed. A domain carries transit traffic only with `transit: true`; transit uses each flow's ends.
- **BREAKING — Demands:** write `destination`. One grouped end creates one branch per group. Only two grouped ends
  take `group_mode`, and a retained leaf must have its group label. Scales on nested sets multiply.
- **BREAKING — Requests:** `Request.forwarding_models` lists the forwarding scopes, and each demand identifies its
  position in that list. `Request.admission` moved to `ForwardingModel.admission`. `ForwardingModel` identifies its
  `domain` and `mesh`, holds routing `options` and mesh `count` and `up_to`, and uses `DirectedLink(link, from_)`.
  `RequestDemands.target` and `target_labels` are now `destination` and `destination_labels`.
  `RequestNetwork.routing_domains` gives each `RoutingDomain`'s routers and transit. `GroupChild`, `Model.peers`
  and `export_passes` are removed.
- **Results:** `ScopeKey` identifies a domain or mesh. `ResultStudy.scope_from_a`, `scope_from_b` and `load_scopes`
  carry optional per-scope loads. Attached results can read per-scope amounts and, when retained, loads.
- **Numeric precision:** use a model float's exact binary value in static and time calculations. Fixed
  resolution 2^-24 matches a result quantum of 1/16777216. Replay multiplies the rate and both scales
  exactly before rounding once. At `q = 1`, the float 0.145 at scale 100 asks for 14 units.
- An empty `scale` map is refused when the model is read. A question's `alpha` is refused, naming `scale`.
- **BREAKING — Records:** `count` makes copies without binding a variable. Write `expand.vars` as an ordered list of
  single-column maps. Pair link ends with a shared variable and name a specific wire with `{link, from, to}`.
  Time facts are reserved for the simulator language. Keep them under `attrs`.
- **BREAKING — Selection:** `disabled`, `active_only` and `include_disabled` are refused. Leave an out-of-service
  element out of the model.
- **BREAKING — Physical world:** `via` names a carrier with ends or maps carriers to circuit counts. Write total
  `capacity` on forwarding links only. A forwarding link with nonzero `capacity` and all `via` counts zero is refused.
  Links have no `length` of their own. A failed room cuts its carriers, not routers located only at the enclosing
  site.
- **BREAKING — Equipment:** use `capex_per_length`, `power` and `power_max`. Divide per-kilometre prices by 1,000
  when migrating a model in metres. `model_cost` returns exact totals and refuses missing prices, power or lengths.
  A by-end hardware key resolves to an endpoint by address. Extra component facts belong under `attrs`.
- **BREAKING — Cost records:** `Installed.end`, `Apart.end` and `active` are removed (read the node and the link's
  ends); `power_watts`, `power_watts_max` become `power`, `power_max`; `no_price`, `NoPrice` and `aggregation_level`
  are removed. `CostRequest` is removed.
- **BREAKING — Results:** columns have stated and absent states. Missing facts or rules raise `Refused`. Reports,
  partial cost totals, `Study.status` and `Study.message` are removed. Read `Study.failure` for case failures.
- **BREAKING — Refusals:** a pick over an empty pool, a comparison on an unstated `length`, and a `via` whose link end
  has no `location` are refused. `discard_reasons` gives `filtered` where it gave `empty_selection`.
- **BREAKING — Picks:** use `any` instead of `choice` and state every selected weight. Exact weighted limits count
  subsets, not orders. A zero weight excludes the element.
- **BREAKING — Alternatives:** write one model per alternative. The `plan` section is refused.
- A rule that sets one requirement's `question` keeps the questions other requirements write. A rule that sets a different `question` on a requirement that writes its own is refused (`stated-twice`).
- **BREAKING** A leaf requirement without an effective `max_loss` or `max_fill` is refused when the model is read.
  The retired `answer` and `draw` fields are refused.
- Stored models report an overly deep JSON member at that member on all supported Python versions.
- **Internal:** The evaluation order expands each distinct read once and shares it between the steps that make
  it, in one graph of steps and shared reads. Consecutive whole-field map merges in a batch share one working copy
  of the column. Built models are unchanged.
- **Internal:** Physical relation levels reuse the declared generic tables while the declaration shape is unchanged.

### Fixed
- **Placement bounds:** `max_delay` checks the named demands after priority sorting, so their counts and verdict
  no longer use other demands' measurements.
- **Path exclusions:** Excluding a link holder that has no forwarding wires leaves a demand or `max_flow`
  question unrestricted by that holder; it used to hand the solver a row outside the network. Recorded hard and
  soft drains and time-answer changes no longer list such a holder either.
- **Rules and reference selections:** A rule that reads or sets an equipment reference that does not resolve
  (a node's, a link end's or a physical element's `hardware` component or default optic, for example a selection
  that names two components), or reads a link's unresolved `via`, is refused at the field that names the reference.
  Declarations that select through such a reference also report its own refusal. These reads could raise an internal
  `KeyError`, report `stated-twice` with the unresolved selection, or match the failed reference as unwritten.
  A rule or declaration that reads a conditional `via` now waits for the rules that set the fields its selection
  reads. Before, it could read the carrier too early and match the wrong one. A model in which that reader also
  feeds those rules is refused as `cycle`, as it already was for equipment.
- **BREAKING — Column reads:** `Column.value_at(row)` raises `ValueError` with the row number and cell state when
  the cell is not stated. Use `decode` to read rows that may contain `Absent()`.
- **Recorded tables:** `attach` refuses a result that departs from `Request.replays` (another or a missing table, replay
  amounts missing, not whole counts or contradicting the study or its leaves, another admission, or offers other than a
  table's recorded ones or not sent whole) or that replays without a plan, naming the question, study and first case
  that departs, instead of publishing it as the table's answer.
- **Numbers YAML reads two ways:** The reader refuses every plain number spelling that YAML 1.1 and 1.2 read
  differently, as the language states, including `1.0_2`, `0x1_0` and `+0x10`, which it read as YAML 1.1 does. It
  also refuses `+.5` and `-.5`, which YAML 1.2 reads as numbers and PyYAML as text. Text tagged `!!str` is read as
  text. The writer quotes text spelled so.
- **Link holders:** Naming a holder selects it even when its wires have end selections that use `match`.
  A failure of the holder takes down all its wires as one pick. Both the holder and its held links can
  use `match` in their end selections at any depth.
- **Worker errors:** `Refused` and `MissingInput` preserve their messages and structured diagnostics through
  pickle and spawned Python workers.

### Removed

- **BREAKING** Remove `netlab_model.netgraph` (`run`, `prepare`, `quantum`, `NetGraphError`) and the `netgraph` extra.
  Answer questions with `ngraph run MODEL`, or from Python with `ngraph.frontend.run(request)` and `attach`.
  `ngraph.frontend.quantum(request)` gives NetGraph's quantum.
- Remove the case-zero projections `Study.outputs` and `ResultStudy.outputs`. Read typed values with
  `Study.output(name, case, state)`.

### Added

- Export the request and result records used by a solver front end.
- Read optional study outputs by case and forwarding state.
- Read tunnel counts through the attached study, including plans and evaluations at each requested count.
- Read direct question references with `question_dependencies(model)`.
- Multiply the effective demand rates of a placement by a literal `scale`.
- Resolve grouped `max_flow` ends into ordered capacity pairs. Evaluate grouped questions with `ngraph.frontend`.

- Save prepared models with `save_model` and restore them with `load_model`.
- Give a family member its own value in a keyed record. For example, with
  `leaf: {count: 4, hardware: {component: X}}`, add
  `'leaf[3]': {hardware: {component: Y}}` to upgrade that member. Defining
  fields such as `count`, `ends` and a demand's `rate` must still agree.
  A value a family takes from its blueprint is changed for one member through a blueprint parameter
  (see `docs/limits.md`).
- Verify recorded forwarding tables with `ask` for NetGraph to replay.
  Read tables with `Study.table` and record snapshots with `forwarding_records`.
  Load separate `Results` with `build_results` or `read_results`.
- Read and compose marked YAML records, build models from Python records, and write YAML.
- Inspect node and link tables with source places. Forwarding links require capacity; a holder's capacity is the sum
  of what it holds.
- Run model questions with NetGraph using `ngraph run MODEL` or `ngraph.frontend.run(request)` from Python.
  Read maximum flows by pair with `Study.pairs` and the supported demand multiplier with `Answer.scalar`.
- Choose rate units, resolution and precision and set a forwarding preset
  or an explicit forwarding model. Choose ordered or simultaneous
  placement, set the number of workers and request the outputs supported
  by each question type. To scale a placement by a
  `MaximumSupportedDemand` result, name the question in `scale.questions`
  and supply its answer to `ask(..., answers=...)`.
- Choose how to pair demand endpoints with `mode` and how to distribute
  traffic across groups with `group_by` and `group_mode`. Set placement
  order with `priority` and multiply a demand's rate with the demand's
  or its set's `scale`. Use `Study.account` to see how much traffic was
  declared, resolved or discarded, and `Study.discard_reasons` to see
  why traffic was discarded.
- Require `mode` for a demand end with several leaves, `group_by` with
  an explicit `group_mode`, and a demand selection for placement.
  Refuse differently typed group labels with the same spelling,
  unsupported overlaps and negative scales. Report demand tag values
  that no selection reads as `tag-value-unread`.
- Set facts on selected elements with rules and use selections to group
  expansion columns or choose link ends. Resolve dependencies from the
  fields and populations each computation reads, and report cycles with
  their statement places.
- Address counted members by group or cycle position, and bind names and
  indices in references and rule selections.
- Compose links held by other links. Read exact capacities from circuit
  counts and validate holder sums.
- Model physical places, segments and carriers. Read chain and link lengths,
  and expose unknown ends, candidate carriers and the places supporting each
  effective value.
- Read effective link service state from holding records and end nodes.
- Inspect what a domain contains, including members brought in through
  nested domains. Set `disabled` on a domain to put its contained nodes and
  wires out of service and trace the outage to its source.
- Compare resolved network and domain views with `view_digest(model)`.
- Resolve equipment references at read. A name, a list of one, or a
  selector finding one component gives its address. Refuse missing
  references and components that state both `capex` and `capex_per_km`.
- Read exact equipment cost and power with `model_cost`, including physical prices and maximum power.
  Use `CostPower` to set the aggregation depth and whether to include disabled equipment.
- Read `ports`, `reach` and `power_space` questions and `capacities: reach`
  as written. Asking for those operations raises `not-said`.
- Validate failure sets, policies and study references at read. Report short
  pools and missing effective weights.
- Build exact failure cases and chances with `ask`. Use `iterations` and `seed` to draw cases in `ask`, with
  the first draw retained in each case.
- Place each failure case in the requested states. Read excused traffic and
  the losses due to path or capacity separately. Ask a requirement to check
  total losses and the link fill of its selected demands in joint placement.
- Inspect a wire's routing pair and the reason for that pair, and read
  each routing domain's router roster. Read live meetings and exchanges
  between routing domains and inspect permitted passes with
  `export_passes(model, domain)`.

- Name the demands missing forwarding when refusing a placement over
  multiple routing domains.
- Count a failure pick certain to take all or none of its pool as one
  exact outcome.
- Refuse number and text group labels with the same spelling across
  demand ends when placement compares those labels.

### Changed

- Draw failure studies in `ask` and read their cases through `request.studies`. Exact mode intervals and
  probability thresholds can change a seeded draw. With seed 0 and probability `0.7579544029403025`,
  the selected element now fails. `ask` now raises the refusals that the NetGraph bridge's `run` raised when
  resolving a drawn case. These include stale and repair with partially failed circuits, and `not-said` when a
  drawn physical failure's consequence is unknown. Weighted picks now draw with weights outside the binary64
  range, which previously caused a refusal.
- Read cost aggregation depth and the disabled-equipment option into the request and refuse invalid values in `ask`.
- Refuse stale and repair in `ask` when a materialized placement case reduces capacity through circuit loss, before checking engine forwarding options.
- Name the replacements for NetGraph's old link `cost` and demand `volume`, `preset` and `model` fields.
- Refuse a link whose `via` or `circuits.via` names a physical place.
- Expose study amounts in the model's rate unit through `Study.value`.
- Document how a recorded forwarding table reads a demand's admission.
- Explain how to replace a cycle in a producer document with a copy.
- Show how to move a blueprint's value to a parameter when one member needs its own value.
- Simplify comments in the statement examples.
- Document the public methods and properties of the exported types.
- Two statements that give keys for a `circuits.via` or table
  `forwarding.domain` map at the same level must resolve to the same map.
  Otherwise the model refuses both statements.
- YAML and producer documents refuse values nested more than 100 keys or
  list positions below the root.
- A selection in a recorded case's `failed` list can fail a holder link
  together with its held links. An address with `**` selects only leaf nodes
  or forwarding links, as in a failure set.
- An optic listed apart from the cost totals reports unstated cost and power
  as `None`, including when a held component leaves an amount unstated.
- Conflicts while composing a rule's map name the affected element. Refusals
  of link ends outside a carrier name the carrier.
- Rules, grouped columns, domain selections and failure-set selections use
  effective link capacities and lengths. The `length` and `reach` fields use
  the model's length unit, in kilometres by default.
- Placement requests use effective link capacities.
- Refusals of misspelled option values list the allowed words.

- Read one model file with `read_model(path, libraries=[...])` or build one
  producer document with `build_model(document, libraries=[...])`. Pass file
  paths as strings or path-like objects. Libraries can supply blueprints and
  components and use their own `vars` for YAML anchors. Each definition belongs
  to one file. `write_model` writes one YAML document with the library definitions
  included. Read that document on its own.
- Refuse undeclared record keys with `unknown-key`.
- Expose frozen tables in address order, with exact numeric columns and
  source places. Invalid input carries structured refusals.
- Request public link loads with `outputs.edge_flows`.
- Compose counted and expanded member records with parameterized blueprints.
  Select rows with addresses and typed conditions.
- `Model.__eq__` now compares each statement's static form.
  Reordering the libraries preserves equality. A written model reads back as
  an equal model.
  The comparison preserves variable names, address spellings that depend
  on the holder, and the distinction between a selector and a literal
  address. Compare the tables for resolved values, or the view digest for
  the network and domains. `write_model` refuses with `missing-rule` and
  names both places when two forms appear at one key path for a field
  that does not unite. A domain's `exports` uses its canonical passes for
  comparison and the view digest. A selector and the addresses it finds
  give the same value there. The writer keeps the first of several agreeing
  export statements at one key path.
