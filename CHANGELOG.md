# Changelog

This project follows Keep a Changelog and Semantic Versioning.

## [0.5.0] - YYYY-MM-DD

A model can now say how demand is uncertain or changes through the day, what automation drains, how a new version or capacity is rolled out in stages, and what maintenance may take down at once. Maintenance plans and limits by class have a new form, so some models written for 0.4.1 need the edits below. Saved models and answers files of 0.4.1 do not open, and in time questions the same `seed` can draw other random failures. A controller now lays the LSPs of all its meshes of one priority one at a time, so questions with `centralized_te` meshes give other answers. Ask them again.

### Changed

- **Several tails in one demand of a mesh**: **BREAKING** the language now says how a mesh divides a demand with
  `mode: combine`: over the tails of least metric first, in equal shares at one metric, with capacity only as a limit.
  NetGraph 0.29.0 began with the tail that had the most room, so ask such questions again. See [Several tails in one
  demand](docs/language.md#several-tails-in-one-demand).
- **Demands in separate networks**: **BREAKING** a question is refused if its demands lie in networks that no link
  joins, such as the planes of a backbone, and a failure or work can take out an end of one. The answer read as if
  nothing were lost. Write demands between sites that enter all planes, ask about each network in its own question, or
  write `max_excused`. See [Demands in separate networks](docs/language.md#demands-in-separate-networks).
- **Writing answers**: `project_answers` checks the finished document once, also against the model and the
  requests, where it checked the document alone and proved each scale a second time. Pass `worst_loads=True` to
  keep the loads of a `max_scale` answer only where they limit the scale, and `check=False` if you give the
  final document to `build_answers` yourself.
- **Misspelt names**: a refusal of an unknown field or section suggests the closest declared name and points to the place in the source.
- **Model files**: **BREAKING** the forms on the left are refused. Write the new ones:

  | 0.4.1 | 0.5.0 |
  |---|---|
  | `drain: hard` in a maintenance plan | `phases: [{drain: hard}]` |
  | `gate: operating` | `gate: [operating]` |
  | `limits: [{group_by: attrs.site, per_group: 1}]` in a maintenance plan | `max_unavailable: {nodes: 1, counts: [maintenance]}` on a domain for each site. It holds for all plans together, and without `counts` failures and automation use it too |
  | `mitigation_time: 300` on nodes | a [health policy](docs/language.md#health-policies) for the same nodes: `{nodes: [r1, r2], require: {min_passing: 100%}, for: 300, phases: [{drain: hard}]}`. It reacts to `down` as well as `drop`. For a physical element, select the nodes or links that depend on it. `mitigation_time: never` has no replacement, so delete it |
  | `expand_groups: true` on a failure policy | the domain that fails, as in `{domains: duct}`, and the link where a port fails alone. For `any: 1` over links, write a mode for each link, with the `weight_by` value of the link (or 1) as its weight and the failure domains that hold the link, or the link itself, as its failures. A failure no longer spreads along a chain of overlapping domains: with domains of the links `a, b, c` and `c, d, e`, a hit on `a` took down all five and now takes down the first three, so the modes keep the chances but fewer elements can fail. See [shared risks](docs/language.md#shared-risks-and-single-ports) |
  | `max_loss: {gold: 0}`, and the same for `max_delay` | `max_loss: [{demands: gold, limit: 0}]`, where `demands` is any selection |

- **Saved models**: as after every new version, `load_model` opens no file that an earlier one saved. Build the model from its source and save it again.
- **Answers files**: **BREAKING** every file is `netlab-answers/10`, and files of earlier releases, `netlab-answers/2` to `6`, do not open, so run the questions again. A program that reads the file must follow these changes:
  - A computed placement stores the readings of a case in columns, and one that equals that of case 0 as a reference to
    it. `unfold_case` gives a case as rows. [Computed placement answers](docs/placement-answers.md) describes the form.
  - A violation of a limit from a list has `key`, the place of the limit in the list from 0, in place of `demands`. For `max_delay`, the entry of `delay_bounds` with that `key` gives the demands. For the limits on loss and excused traffic, match both `bound` and `key` in `loss_bounds`. A single limit has no `key` in its violations and `null` in the bounds.
  - A pair of a replayed table names its `destinations`, before `targets`, and `most_loaded_wires` gives the capacity before failures as `configured`, before `capacity`.
  - `cause_weights` of a static case and `loss` of a load series are always there. `"loss": null` says that the loss was not recorded.
  - `convergence` of a time run gives the start of the final stable interval as `stable_from`, before `start`.
  - A time run can keep `fullest`, the direction with the greatest share of its capacity in use in each interval.
  - A time run can keep recovery steps and forwarding changes, including local delivery and tunnel termination. Each step names its event or marks the cause unknown.
    A change of mesh routes also names the cycle of the controller that made it, with the times at which the cycle read
    the network and had its answer. See [recovery](docs/results.md#recovery).
  - The `cause` of `failed` and `repaired` in a time run is a record: `{kind: case, failure}`, `{kind: process}` or
    `{kind: value, failure}`. It was the name of the failure set, or for a random process that of the element.
  - `within` in the counts of a delay limit is a number, or `[96, 97]` if the solver proved only the least and the most
    units in time. The `value` of a violation is then the pair of their late shares. In Python both are tuples.
  - Each case of a `max_scale` answer has an `offer` with the rates that it offers and excuses at a scale of 1, in Python
    `study.offer(case)`.
  - A tunnel in the events of a time run has `lsps`, the numbers of the LSPs that take its path, in place of `weight`.
  - The plan of a mesh has `pairs`, with a record for each head and tail, in place of `tunnels_per_head`, `design_by_head`, `heads_with_capacity`, `insufficient_resolution` and the sizes per tunnel. `TunnelPlan` in Python has changed in the same way.
- **`centralized_te` meshes**: **BREAKING** the controller lays the LSPs of all pairs of a head and a tail in one priority in rounds, on one common remainder of the links. An LSP whose share fits on no path is laid with less. Before, the LSPs of all heads of a demand had one common size, and pairs and meshes did not see each other. With `count: {up_to: N}`, each pair gets its own count. See [how a controller lays LSPs](docs/language.md#how-a-controller-lays-lsps).
- **`centralized_te` meshes without enough room**: **BREAKING** the language now says who gets the room if not everything fits: all demands of a priority share it in proportion to what they ask, before the LSPs are laid. An address decides only the last unit and the order of whole LSPs. The same rule divides a demand with several tails, and `admission: controlled` keeps the share to each tail. See [when not everything fits](docs/language.md#when-not-everything-fits).
- **Capacity between priorities**: **BREAKING** a `centralized_te` mesh is laid on what the plans of older meshes leave, and no longer on what their traffic leaves.
- **Loss on a full link in time questions**: each pair of a `pairwise` demand now
  competes for capacity as a demand of its own, as it already did in a placement.
  NetLab-Sim 0.3.0 made the pairs compete together, so delivery by pair and total
  loss can change. Run time questions with `pairwise` demands again. Exact ties
  at the same priority go by demand address, then by pair order.
- **Start of the stable interval**: **BREAKING** `TimeStudy.value("stable_from", case)` replaces `value("convergence", case)`. It is a moment of the run, not the time that routing took.
- **Python, for controllers of tunnels**: **BREAKING** `Tunnel` has `lsps` in place of `weight`, and `TopologyEdge` requires `loads`, the traffic beside the meshes that the link carries by priority.
- **Random failures in time**: **BREAKING** `random_failures` can draw other failures for the same `seed`, because how long an element works before each failure no longer depends on its repair times. Run both sides of a comparison again. Cases drawn from `failures` do not change outside gates.
- **Gates with random draws**: **BREAKING** a gate question with `iterations` can draw other failures for the same `seed`, and so admit other work. Before, a gate with the `seed` of the time question knew the failures of the run in advance.
- **Limits in Python**: **BREAKING** `Request.max_loss` and `Request.delay_bounds` hold `DemandBound` records, which replace `DelayBound`. Each has its `limit`, the `positions` of its demands in the request, and `key`, its place in the list from 0, or `None` for a single number. `Violation.key` replaces `Violation.demands`, and `DelayWithin.key` is such a place too.
- **Probability of a failure in Python**: **BREAKING** `model.failures.column("probability")` is a `ValueColumn`, like `any`, and `model.failures.value("probability", row)` reads one value.
- **New fields of records in Python**: **BREAKING** a program that builds these records itself has to give `Fullest` its `ties`, `BoundTable` its `captured_at`, and `BgpPlan` its `part`, `own_only`, `allowas_in` and `forwarding`.
- **`RoutingDomain`**: **BREAKING** it takes the row of its domain first, as in `RoutingDomain(row=model.domains.row("net"), nodes=(0, 1), transit=True)`.
- **Shared risks in Python**: **BREAKING** `expand_groups` is gone from `FailureEffects.resolve`, `FailureEffects.shared`, `TimedFault`, `ValueFault` and `ValueSource`, and `FailureEffects.expands` with it. A cause takes down what it names and all that this contains.
- **Causes of a case in Python**: **BREAKING** `Cases.causes` and `Cases.traces` hold what the removed `cause_rows` and `trace_rows` held, the effect with the kind and row of the element. `cause_labels(model, causes)` gives the pairs of names that `causes` held. `Cases` requires `cause_weights` after `causes`, where `chances` was, so pass `chances` by name. For a single healthy case, write `cause_weights=((((), 1),),)`.
- **Checked builds**: `build_session()` no longer builds every 32nd model a second time. Set `NETLAB_CHECK_EVERY_BUILD=1` to check every build, as our own tests do.
- **Digest of the model text**: **BREAKING** `Answer.document_digest` is made when it is first read, so `ask` and a static answer no longer write the whole model. `Answer` does not take it as an argument, and `CaseContext` does not hold it: read it from the answer.
- **`case_capacities`**: **BREAKING** call `case_capacities(model, request.network, circuits)`, not `case_capacities(request, circuits)`. Each capacity is a pair, from the two ends of the link, also where both are equal.
- **Refusals**: **BREAKING** the rule `release-1` is now `not-implemented`: the language defines the answer, and this version does not compute it.
- **Defaults of a forwarding**: `ForwardingModel.options` also has the defaults that the routing reads, not only the fields that the model writes.
- **Checks of given answers**: `attach` compares the fullest direction of a case with its loads and capacities, so a solver that leaves it out no longer gets the verdict that `max_utilization` holds. `read_answers` and `build_answers` refuse more files whose counts, limits or violations contradict each other.
- **Python, for programs that answer time questions**: **BREAKING**
  - Build a task as `TimedTask(identity=identity, rank=rank, duration=duration, phases=phases)`. `phases` replaces `drain` and `actions`, `rank` now comes before `duration`, and holds `None` where an element does not state a field.
  - `TimedPlan` has `gate_policies` and no `limits`, and its windows are `Window` records.
  - `TimeCaseResolver.resolve` takes tasks and drained groups in pairs with the position of their phase, and no `mitigations`. `EffectiveTimeCase` has `reactions` in place of `mitigations`, and its `tasks` are such pairs too. `TimeCaseResolver.mitigation_time` is gone.
  - `TimeRequest` requires `health`, `groups` and `limits`. Each `AvailabilityLimit` in `limits` has the allowed number in `max_unavailable`, and `counts` says what uses it up. `gate_reason` requires the instant `at` of each check. An answer to a question with maintenance needs `tasks`, and one with health policies needs `health`.
- **Tasks of a static state**: **BREAKING** if the phases of a plan have different effects, a task in `PlanState.tasks`, in `Violation.state` and in the `state` of an answers file ends with its effect. Unpack it as `plan, kind, target, *effect = task`.
- **Equal order of work**: tasks with an equal or missing `order` are no longer refused before the run. The run ends as `disputed` if they compete.

### Added

- **What an AS announces**: `ebgp_export: own` on a node announces over eBGP only routes with an empty AS path, which lead to the addresses of its own AS, so that a site joined to several backbone planes does not carry traffic between them. Without it a node announces the route that it selected for every address, as before. A model is refused if nodes have `own` and none of them is in a domain with `routing: bgp`. `BgpPlan.own_only` holds these nodes. See [what an AS announces](docs/language.md#what-an-as-announces).
- **One AS number in several places**: `allowas_in: 1` on a node accepts routes whose AS path has the number of its own AS once, so that sites which share an AS number reach each other over the backbone planes between them. Without it a node refuses such routes, as before. The limit counts every occurrence, also those that a drain adds, over eBGP and iBGP. A model is refused if nodes have a limit above 0 and none of them is in a domain with `routing: bgp`. `BgpPlan.allowas_in` has the limit of each node, and `divided_systems(model)` names the AS numbers of several parts. See [what an AS accepts](docs/language.md#what-an-as-accepts).
- **BGP in placement and scale questions**: `placement` and `max_scale` on a domain with `routing: bgp` are answered with the routes on which the network settles after each failure and in each maintenance state, with or without `centralized_te` meshes, and so are gates. They need NetGraph 0.30 and no timers. Without meshes, 0.4.1 refused them. `Request.bgp` holds the sessions for static questions too, `BgpPlan.forwarding` the policy of the domain, and `BgpPlan.part` tells the parts of an AS apart that no link of the AS joins. Inside an AS, both IGPs use a link only while it has capacity in both directions. A case whose outcome can depend on earlier failures gets no result, and a work whose gate needs it does not start. See [settled BGP](docs/language.md#settled-bgp) for what is still refused, and [limits](docs/limits.md#routing-and-demands) for traffic that crosses an AS on its way.
- **Demand names of a request**: `Request.demand_names` holds the addresses of the demands in the order of the request. An answer takes them from there for all its cases.
- **Drains by a longer AS path below a mesh**: a question with a `centralized_te` mesh can use `as_path_prepend`, static and in time.
- **Fullest direction of every case**: an answers file states for each case of a placement the direction with the greatest share of its capacity in use, also without `max_utilization`, and how many others have the same share (`ties`). `study.fullest(case)` reads it, and `Fullest` requires `ties`. It tells how near a design without loss is to its limit, without the loads of all links. With `model=`, `read_answers` checks it against the capacities of the case, and against the loads if the file has them.
- **Loads above the capacity**: with `model=`, `read_answers` and `build_answers` refuse an answer with a load above the capacity that its case leaves the direction. They compare every load of a placement, a scale with its probes, a replay and a maximum flow, wherever the file keeps it, also if it keeps the flows of only some rows. The loads of a `loss_over_time` answer are not compared.
- **Exact numbers as text**: `read_fraction` and `fraction_text` read and write exact fractions of any
  digit count. `display_number` shows up to 12 significant digits and marks
  rounding with `about`.
- **Unread routing facts**: `Model.warnings` names an `asn` or a timer that no routing reads, such as an AS number
  without `routing: bgp`, as an `UnreadField`.
- **Links without a physical route**. `Model.warnings` reports links without `via` between the ends of cut carriers
  as one `UnroutedLinkWarning`, with the number of links and up to three examples.
- **Warnings about quantities**: `Model.warnings` reports when the demands of a question exceed what a node can send,
  and when the typical power of a component exceeds its stated maximum.
- **The fields of the language**: `fields` gives the description of each field and the questions that it applies to.
- **Places in the source**: `Model.places_at` reads several places together, and `Model.named_value_places` gives the
  places where a variable is used and where it is declared.
- **References**: `references` finds where a model names a record, with source places. It also reads a YAML draft that
  does not build yet, and then gives the position of each name in the text and the parts that it could not read.
- **What an edit changes**: `changes` lists the values in which two built models differ. It also takes the result of `model_facts` in place of a model, so comparing one model with many reads it once.
- **Plan of each pair**: `PairPlan` says how much the LSPs from a head to a tail were laid for, how much they are planned with, and how many are up.
- **Units on an LSP**: `lsp_units` gives the units that each LSP takes.
- **Uncertain demand**: `scale: {mean: 1, distribution: lognormal, sigma: 0.3}` draws the demand together with the failures, once for each draw of a placement or run of a time question. See [uncertain demand](docs/language.md#uncertain-demand).
- **Demand that changes with time**: the scale, mean or spread of a demand can be a series of values, such as day and night. `redraw` draws again within a run, and `at` asks a static question about one moment. See [demand profiles](docs/language.md#demand-profiles).
- **Paths laid for a forecast**: `traffic_matrix: forecast` or `measured` on `centralized_te` says which demand the paths are computed for, and `headroom` widens the forecast. A placement needs one of the two if uncertain demand uses that `centralized_te` or can take its capacity. Meshes in `loss_over_time` need `measured` if demand is uncertain or changes with time.
- **Limits on loss**: `max_loss_ratio` bounds the lost share of the offered traffic, and `max_excused` the traffic whose ends are down. `max_loss: 0` alone allows maintenance that takes down all servers of a class, since their traffic is not offered.
- **Health policies**: the section `health` says what must be up (`min_up`) or pass traffic (`min_passing`) in each node, link or domain, and what automation drains when it is not. See [health policies](docs/language.md#health-policies).
- **Maintenance in phases**: a plan can drain an element, take it down with `effect: down` and drain it again. `windows` can repeat with `period`. `select: {physical: ...}` works on a cable or a site with all that depends on it. `max_parallel` limits the tasks of a plan, `require` says what must hold on an element before its work starts, and `phases: []` is work that leaves traffic up. Static questions ask about each phase. Plans take `attrs`, `count`, `expand` and rules like other records. See [maintenance in time](docs/language.md#maintenance-in-time).
- **Limits on unavailable elements**: `max_unavailable` on a domain limits how many nodes, links or domains may be out of service at once, as a number or a share. In time questions it counts all plans, failures and automation. See [limits](docs/language.md#limits-on-unavailable-elements).
- **Campaigns**: the section `campaigns` takes a new value, such as a software version or a link `capacity`, to elements in stages. It waits for health between stages and can roll back. See [campaigns](docs/language.md#campaigns).
- **Failures that follow a value**: a failure set can match a value that a campaign installs, so a faulty version fails only the elements that have it. See [failures that follow a value](docs/language.md#failures-that-follow-a-value).
- **Deadline of the work**: `finish_by` on a time question, and `Answer.maintenance_finish()` for the share of runs that met it.
- **Announced outages**: `notice: 3` in an item of `outages` says how long before its start an outage is known. See [announced outages](docs/language.md#announced-outages).
- **What a node requires**: `requires` takes a node down when too few of its physical elements, such as power feeds, are up. See [what a node requires](docs/language.md#what-a-node-requires).
- **Failure rates**: `time_to_failure: {rate: {events: 1, length: 1000, duration: 31536000}}` gives a rate per length of cable, and `probability: steady_state` in a failure set takes the share of time that an element spends in repair. See [failure rates and availability](docs/language.md#failure-rates-and-availability).
- **More in time answers**: `TimeRunResult` has `health`, `tasks`, `campaigns` and `values`, and `Answer.lost_by("attrs.class")` adds up the losses by any field of the demands. See [time answers](docs/results.md#time-answers).
- **Loads of selected cases**: a placement can keep the loads of the cases that the caller selects, without those of all
  others. They are in `Answer.selected_loads` and in the readings of an answers file. See [loads of selected
  cases](docs/results.md#loads-of-selected-cases).
- **Loads of a scale search**: `Study.loads` and the answers file keep the loads of a `max_scale` question at the scale that each case found, if the solver gives them.
- **Answers checked against their model**: `read_answers(path, model=model)` also checks what each question fixes: the network, the studies, cases and causes, the demands with their rates and ends, the names of links and nodes, the units, scales, seeds and limits, and the settings of time runs. It checks loads, the fullest direction and the capacity left free in static answers against the capacities in force, and the size of the network in `units_report`. What only a solver measures is compared with the rest of the document, not with the model. See [answers documents](docs/results.md).
- **Rules of the model in Python**: `question_limits`, `planned_demands`, `time_question_refusal`, `open_capacities`, `value_sources`, `flow_excused`, `Table.row`, `Table.value`, `links.reference`, `Study.search`, `number_text`, `version_mismatch` and others give programs what they had to work out themselves. `model.units.effective_rate`, `effective_length` and `effective_time` give the unit in force. See [the calls](docs/results.md#the-calls).

### Fixed

- **Place of a wrong name**: a refusal of a name in `maintenance` or `campaigns` of a question marks the name also if a
  rule wrote the list. If `with_vars` supplied the name, it says so, also after save and load. A plan that a list
  names twice is marked at both places.
- **One refusal for one fault**. A family whose rule contradicts it, a demand family whose sources need a `mode`, a `via` that many
  links read, and equal routing domains gave a refusal for every member or pair. The fault is now given once. It names the first
  member, or all links that read the same wrong carrier.
- **Answers with thousands of demands** are written and checked faster.
- **Models with rules** build faster. One rule made the build order every reference in the model, also those that no rule can touch, and
  on a network of 1,367 links that took 0.5 s of 1.3 s. References that depend on nothing computed now stay out of that work, and one
  rule adds 0.12 s. Rules act in the same order, and refusals, their places and the built model are the same.
- **One name for the end of a link**. In 0.4, `hardware` on a link kept each end as a rule or a record had written it, so
  `match: {hardware./A/core.component: O}` missed an end that was written `A/core`. A condition, a rule and
  `links.column("hardware./A/core.component")` now find the end in either spelling. A link written inside a node `S` has
  the ends `r` and `/S/r`, and a rule can also write `S/r`, as anywhere else in rules. The table shows the shortest
  spelling, `A/core` or `r`, also where a rule wrote `/A/core`. Reads such as `metric./S/r` and `via./f` work the same
  way, and two maps of `capacity`, `metric` or `delay` agree when they give the same ends the same values. Two spellings
  of one end in one map are one key, and if their values differ, the refusal names both places. A program that edits a
  link's record can ask `model.links.end_rows(row, "/S/r")` which end a written key names, instead of comparing texts.
- **Failure domain for one wire**. A member written as `links: {link: ab, from: a, to: b}` now joins the domain.
  When the domain fails, both directions of that wire go down. Rebuild affected prepared models from source and rerun
  their studies, since earlier answers could have omitted the failure case.
- **Addresses of individual wires**. A wire address can read the bound indices of a family or an `expand` member
  in its link and both ends. Refusals show how to write the two ends of a wire and where to put a filter on it.
- **Meshes over BGP in static questions**: **BREAKING** a static question whose demands all belong to meshes was answered in a domain with `routing: bgp`, with LSPs from the source of a demand to its destination across all AS numbers. It could show loss where there is none, or none where there is. The LSPs now stay inside each AS and follow the exits that BGP chooses, so run these questions again. See [settled BGP](docs/language.md#settled-bgp).
- **Many draws over many elements**: `ask` draws a failure set with `probability`
  or `weight_by` faster. The draws stay the same, except that two elements of a
  weighted pick that are too close for floats, or whose weights are below
  1e-307, are now compared with 50 digits. A weighted draw is thus the same on
  every machine.
- **Large records of time runs**: `build_answers`, `build_results` and `read_results` take less time for the rows of time runs. The answers of 100 failures with 9,900 demands, with delivery and recovery, take 3 s, before 16 s.
- **Random failures stated only by a rule** had no effect if no question of the model stated `random_failures` itself, whether the rule set `random_failures` or `random_failures.links`. They now run, so such a question can show losses where it showed none.
- **Outage events**: `attach` refuses an `outage_start` or `outage_end` that no outage of the question has.
- **Recorded time events**: `build_results` and `read_results` check the shape of
  `element`, `cause`, `change`, `set`, `added` and `removed` even when the run has no recovery record.
  A refusal gives the field path. For a file, it also gives the line and column.
- **Weight of a replayed table**: a question that replays one recorded table without `failures` has `cause_weights` too, so its answer says that the whole weight has no cause.
- **Load series without loss** was refused in answers files of version 4 and later. See [answers documents](docs/results.md#answers-documents).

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
