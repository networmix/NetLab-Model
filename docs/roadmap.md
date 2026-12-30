# Roadmap

This page is for maintainers. It is the product's rolling roadmap and the only place that records planned and
deferred work and its state. The user documentation describes what the product does today; nothing on this page is
available until its row says so.

## Status values

**Contract**

- `pending`: the item needs a reviewed design before work starts; the link names the current source.
- `ready`: the linked design holds a reviewed contract for the item.
- `not needed`: the Work cell states the change completely.
- `—`: delivered before this roadmap; the code and user documentation define the behaviour.

**Implementation**

- `planned`: none of the item is in the product.
- `partly implemented`: part of it is; the evidence names which part.
- `implemented`: the item is in the product.

## Maintaining the roadmap

- One row per planned item. IDs never change and are never reused; a split gets new IDs and the old one leaves the
  table. A need in another repository is written `<repository>:<ID>`.
- A row changes in the commit that changes its item: its scope, its needs, its contract or its implementation. Its
  evidence names in-repository witnesses (tests, documents, reports); a row never names the commit that changes it.
- An implemented row may leave the table once a release has shipped it and no row needs it; the repository's changelog
  or its dated history reports keep it.
- Status words live only on this page. Designs state requirements; the changelog or the dated history reports say what
  shipped.
  When this page and a design disagree on order or needs, this page wins; on behaviour, the design wins.
- The page records product facts, not how the work is run: an effort's plans, reviews and CI results stay in its own
  records.
- An item moves from Deferred to Planned on the maintainer's decision, and gets its ID then.

## Planned

| ID | Work | Needs | Contract | Implementation | Evidence |
|---|---|---|---|---|---|
| M-1 | Publish engine-independent requests, results and question dependencies. Carry plan states and bounds on the request, inherit the quantum of a scale answer, and keep optional outputs by case. | – | ready ([results](results.md#asking-a-question)) | implemented | [Study outputs](results.md#a-study), [result and dependency tests](../tests/test_result_outputs.py) |
| M-5 | Accept a literal question scale, multiplied by the demand scale. Allow `group_by` on `max_flow` ends to answer a matrix of group pairs. | NetGraph:NG-9 | ready ([question syntax](language.md#11-questions)) | implemented | [Scale and grouped request tests](../tests/test_placement_requests.py). |
| M-6 | Draw and resolve study cases in `ask` with exact thresholds and a stream keyed by seed and draw index, retaining counts and first traces. Keep partial-circuit changes on the cases after drawing. | M-1 | not needed | implemented | [Failure studies](language.md#10-failures-and-maintenance), [sampler tests](../tests/test_failure_consequences.py), [seed tests](../tests/test_time_cases.py) |
| M-7 | Install and develop the module without engine dependencies. Run model questions with NetGraph. Read optional outputs by case with `Study.output(name, case)`. | NetGraph:NG-13 | not needed | implemented | [Installation and first model](../README.md), [study outputs](results.md#a-study), [engine-free import test](../tests/test_model.py), [replay tests](../tests/test_replay_capacity.py) |
| M-8 | Hand recorded tables to NetGraph's replay through the public plan `Request.replays`. Use floored available capacity for capture admission and target delivery in the solver, and refuse a positive capacity below one quantum. Share a full direction among contending rows of one priority. | NetGraph:NG-14, NetGraph:NG-15 (paired) | ready ([recorded forwarding tables](language.md#15-recorded-forwarding-tables), [request records](results.md#for-solver-front-ends)) | implemented | [Replay plan tests](../tests/test_replay_plan.py), [table handover and replay tests](../tests/test_replay_capacity.py) |
| M-10 | Bind time questions, timed maintenance and outages. Draw element failure processes and resolve the active case. Read, attach and export typed time results. | M-1, M-6 | ready ([time language](language.md#19-time-questions), [results](results.md#time-answers)) | implemented | [Question binding](../tests/test_time_questions.py), [time tables](../tests/test_time_results.py), [processes and cases](../tests/test_time_cases.py), [time export](../tests/test_answers_document.py) |
| M-11 | Own the shared format of answers documents. Keep pool entrances distinct by destination tail and choose recorded replays from the request. Check time results at attachment against the export contract. Read the complete document and judge successful eligible placements. Write a source case one way in static and time answers: consequences as targets and causes as `{failure, effect, element}`, with the module writing a time run's case from its plan. | M-1, M-10 | ready ([answers documents](results.md#answers-documents)) | implemented | [Schema](../src/netlab_model/ANSWERS.json), [round trips and replay](../tests/test_answers_document.py), [time attachment contract](../tests/test_answers_boundary.py), [one source case in both answers](../tests/test_answers_causes.py) |
| M-12 | Ask a static gate question on a time run's state with `ask(..., base=)`, resolving its failures with the state's causes and numbering its cases by cause. A base belongs to the model it was resolved on, physical records included. Locate a refusal before any case in the model or the table read, and accept only the based `ask` of the named question as gate evidence. Use the model’s seed for draws and report it in the answer. `Model.with_seed` gives a model with another seed. Bind a base's drains to the tasks and health groups it was resolved with. | M-10, M-11 | ready ([gates on a run's state](language.md#maintenance-in-time), [asking a question](results.md#asking-a-question)) | implemented | [Based asks and gate evidence](../tests/test_ask_base.py), [seeds](../tests/test_with_seed.py) |
| M-15 | Let a demand or demand set name the nodes, links and directions its paths must not use, united over sets and rules and resolved after them; apply it to placement, maximum scale and `max_flow`. Refuse an excluded endpoint, a pinned route or support through an exclusion, and restricted demands under computed `wcmp_controller` or in time questions. Check reachable positive hops in recorded tables. | NetGraph:NG-16 (paired) | ready ([exclusions](language.md#keeping-traffic-off-named-paths), [request records](results.md#for-solver-front-ends)) | implemented | [Request and replay checks](../tests/test_exclusions.py), [routing examples](language.md#keeping-traffic-off-named-paths). |
| M-18 | Record the load and capacity of selected link directions over a time run. Bind the selection to the request's network, check the directions and their intervals, and read and write them in answers documents, including sparse loss rows by location, cause and priority. Carry the size-limit diagnostic with the live answer, outside the document. Name the public binding operation and the diagnostic's carrier first. Measure the size of the series and the cost of checking it on a time model derived from the national backbone design (6,766 directions) with an explicit `units.resolution`. | M-10, M-11 | ready ([time load series](design/time-load-series.md)) | implemented | [Selection and diagnostic](../tests/test_load_series.py), [checks and documents](../tests/test_load_documents.py), [exports](../tests/test_public_surface.py) |
| M-22 | Supply converged Open/R costs and bidirectional adjacencies for static routing, including zero capacity in one direction and maintenance states. | M-21 | ready ([Open/R](language.md#8-domains-and-routing)) | implemented | [Static and time requests](../tests/test_open_r.py) |
| M-21 | Select Open/R alone or under BGP in a time question. | M-20 | ready ([Open/R](language.md#8-domains-and-routing)) | implemented | [Binding tests](../tests/test_bgp.py) |
| M-20 | Write BGP as a domain's routing, with an AS number on each node. Derive the eBGP sessions, the iBGP mesh and the links of the IGP, and hand them to the static and time solvers, also for meshes. Drain by a longer AS path. Refuse an incomplete network, a drain its routing does not read, and what a settled state cannot answer. | M-10 | ready ([BGP and drain](language.md#8-domains-and-routing), [solver records](results.md#for-solver-front-ends)) | implemented | [BGP tests](../tests/test_bgp.py) |
| M-23 | Use the meshes of a domain in a time question, checking its routing and theirs before asking for timers. Bind the controller's period, delay and first read, written as `worst`, `mean` or a time, keep the default in one place, and define the records a simulator and a tunnel placer exchange. Record the controller and its tunnel changes in the answer. Split the reactions of a tunnel head between `local_repair` and `switchover` without overlap. | M-10, M-20 | ready ([tunnels in time](language.md#tunnels-in-time), [time answers](results.md#time-answers)) | implemented | [Controller tests](../tests/test_tunnel_controller.py) |
| M-24 | Draw uncertain demand in a placement: a `scale` with a mean, a distribution and a spread, one draw for each record that states it. Say which demand a controller laid its paths for, with `traffic_matrix` and `headroom`. Bound the lost share, and give each class of demands its own limit. Keep every draw's factors in the answer. | M-1 | ready ([uncertain demand](language.md#uncertain-demand), [limits by class](language.md#12-bounds-and-the-verdict)) | implemented | [Draws and limits](../tests/test_drawn_demand.py) |
| M-25 | Draw failures by rate per length and by the share of time in repair. Say in health policies what must be up and which drains follow when it is not, bound unavailable elements on a domain, and give plans phases, periodic windows, a gate per policy and a deadline. Draw demand once per run and bound the traffic excused by ends that are down. | M-10, M-24 | ready ([health policies](language.md#health-policies), [limits](language.md#limits-on-unavailable-elements), [failure rates](language.md#failure-rates-and-availability)) | implemented | [Policies and limits](../tests/test_health.py), [plans](../tests/test_plan_records.py), [static states](../tests/test_static_phases.py), [demand by run](../tests/test_drawn_runs.py), [deadline](../tests/test_finish_by.py) |
| M-26 | Let a gate see announced outages and the returns they bring, drain ahead of them, and give up a start that waited too long. | M-25 | pending ([announced outages](language.md#announced-outages)) | partly implemented | A question states how long ahead the start and the end of an outage are known: [notice tests](../tests/test_outage_notice.py). NetLab-Sim checks gates against both. Nothing drains ahead of an outage or gives up a start |
| M-27 | Take values such as a software version to elements in stages, judge them by health policies, go back when they stay sick, and let failures follow the value, so that a study can count the versions in the network at once. | M-25 | ready ([campaigns](language.md#campaigns)) | implemented | [Campaign tests](../tests/test_campaigns.py), [answers](../tests/test_campaign_answers.py) |
| M-29 | Read piecewise-constant and correlated demand in time, with static slices and lazy clocks for simulation and gate forecasts. | M-25 | ready ([demand profiles](language.md#demand-profiles)) | implemented | [Timeline tests](../tests/test_demand_timeline.py) |

## Deferred

Not scheduled. One entry per item: what it is, and why it is not scheduled or what would make it worth doing.

- **Look up plain link column names directly.** On 61 maximum-scale cases, `LinkTable._spelled` appeared
  in about 8% of command CPU samples, an upper bound for eliminating all spelling work. In
  `src/netlab_model/_tables.py`, try calling `Table.column` directly for a plain string without a dot before
  allocating row numbers for every link. A trial took 10.73, 10.62 and 10.75 seconds with the change only
  in the middle run. The roughly 1% difference needs repeated measurement before adoption. Keep directed
  fields, end aliases, column values and refusals for unknown names identical.
- **One refusal for the same fault in a family.** Most faults of a family are reported once, but a rule that
  contradicts it is reported for every member. A demand with `count: 1000` and `priority: 1` under a rule that sets
  `priority: 2` gives 1,000 refusals with the same two places, and a source whose leaves lack the `group_by` label,
  without `mode`, gives 2,000. They take memory even when the tables fit the build limit. Report an identical fault
  once for the family, at its source place, and keep the faults that belong to single members apart.
- **Reuse assembly for edits to the network.** After an edit of a few values (link capacities, a demand set), build
  the same model as `build_model` does from the edited document, but check again only what the change reaches. Today
  only an edit of a question's seed or grid keeps the network tables. Skipping a computation safely requires tracking
  every input of every check: changing a parent's place can invalidate an unchanged child, and an inserted node
  renumbers the ends of an unchanged link. Compare tables, source places, canonical text and the first refusal with a
  full build. In a 20-row interconnect study measured during the work on 0.5.0, builds (`_load_entries` in
  `src/netlab_model/_model.py`) took 22% of CPU, an upper bound for what reuse can save. Worth doing when build time
  dominates after sharing unchanged steps and running independent designs in parallel; start with one operation whose
  inputs are passed explicitly, such as a capacity change.
- **Read again only the sections that changed.** Each step of a recipe builds a whole model, although a step such as
  `add` changes only `domains`, `failures` and `questions`. Inside one `build_session`, which already keeps the
  compact text of unchanged sections, a build could also keep the entries of sections whose declarations are equal to
  those of the build before it. Steps, refusals and their places would stay as they are, and a preview, which needs a
  model after every step, would gain too. The tables would still be built again, so the gain depends on the model. On
  a plain Clos of 3,552 links written as records a build takes 0.3 s, of which the tables are about two thirds. On a
  recipe's Clos with 3,566 wires, measured during the work on 0.5.0, the last `add` took 2.4 s of processor time, of
  which reading, checking and writing the unchanged sections were at most 1.5 s. Rules, blueprints and variables can
  reach across sections, so equal text of one section is not enough to keep its entry. Worth doing when previews or
  recipes with many steps wait mostly for builds.
- **A failure process event's cause.** In the events of a time run, `failed` and `repaired` have a bare `cause`
  string. For the initial failure of a run it is the failure record (`"cause": "cut"`), for a random process the
  address of the element itself (`"cause": "ab"` on link `ab`). A [failure that follows a
  value](language.md#failures-that-follow-a-value) has the same kinds too. The bare cause does not identify its
  source, above all if a failure record has the name of a link: a reader needs the time of the event and the context
  of the run to distinguish them. Give a process event a form of its own when a reader needs to group events by cause.
- **One group-expansion rule for static and time questions.** `expand_groups` belongs to a failure policy. A static
  question applies it to all sets that the policy picks, while a time question applies it to the policy's own failures
  and never to an outage, which names a set. A time run with both can then match no static case of the same picks.
  Take the failure domains `left` with the links `ab` and `bc`, and `right` with `main` and `extra`. A time question
  with a policy of the set `ab` and `expand_groups: true`, and an outage of `main` over the whole run, takes `ab`,
  `bc` and `main` down. A static policy whose one mode has both sets takes `ab` and `main` down without expansion, and
  `ab`, `bc`, `extra` and `main` with it. All list the same two causes. Worth doing when readers join such time runs
  to static cases; the language must first say how a static policy states the rule for each set.
- **Task subjects in detached time answers.** Without `model=`, `build_answers` and `read_answers` do not compare the
  tasks in a run's events with the task that its `context` names. In an answer to `maintenance: {w: {any: 1}}`, the
  events of the run about link `ab` can name link `ac`, or a link that does not exist, and the document is accepted.
  The model's checks refuse both. Only a document edited by hand has this, and its measured intervals stay true.
  Compare the two when a reader has to trust documents without their model.
- **Answers put together from parts of others.** `build_answers` compares the counts of a document with each other and,
  given the model, all that a question fixes with the model. A document assembled on purpose from parts of true
  answers, with its sums written again, can still pass. Only a new computation tells it apart. Where that matters,
  have NetLab compute the answer again. Worth doing when answers come from a party that is not trusted.
- **One writer of values inside a map.** In `_facts.py`, `assign` and `assign_many` each write a field below a map
  with code of their own (`_map_leaf` and `_insert_leaf`). Give both one writer that keeps the order of the sources,
  the conflicts and the places. Do it with the next change of either.
- **The same families and coordinates for a blueprint and its inline form.** State and test that a network written
  with blueprints and the same network written without them give equal `Table.families` and `Table.coordinates` for
  equal addresses: the pattern of a member's family within its holder, the order of axes, the index value, kind and
  rank for `count` and `expand`, text indexes such as `"1"` and large integers. They agree on a small network with
  `count`, `expand` and links, but no test or document promises it. NetLab groups nodes and links into frames by these
  tables. Worth doing when a reader needs the guarantee for documents it did not write.
- **A value's origin through rules, variables, map keys and save/load.** Keep the file place or API argument that
  supplied each value, and track a map key separately from its value. This changes how values are read, substituted,
  stored in columns and saved, while the known defects only put a refusal at the wrong place:
  - a rule that assigns the maintenance list `[fix, missing]` is refused at the start of the list, not at `missing`. If
    `with_vars` supplied the missing name, the refusal still points at the YAML, also after save and load;
  - for `maintenance: {missing: $plan}`, where the key is the unknown name, the refusal marks the place of the plan's
    value, or no place in a file if the caller replaces the plan;
  - replacing `first` with `fix` through `with_vars` makes `[$first, fix]` a list with a duplicate, and the refusal
    points at the second item, which did not change.
- **Transit-only node drain.** Keep a node reachable at its normal address cost and remove it from transit, as
  with IS-IS overload. Not needed as a maintenance policy today.
- **Hardware checks.** The language gives a component a price and a power. Ports and rates are free tags, which
  NetLab-TopoGen writes and checks while it equips a network, and NetLab warns if the links of a node need more than
  the `attrs.capacity` of its platform. A model that is written by hand gets no check of the capacity of a link
  against the lower rating of its two optics (a 10-unit link with optics rated 8 and 12 exceeds it), nor of the ports
  that its optics use against those of the platform. Worth doing when users equip models without recipes. First define
  the fields for rates, ports and power limits, so that all packages read the same ones.
- **Faster reading of models written as records.** The reader composes and checks each record of a fabric written link
  by link on its own. A build of 4,000 links between 8,000 nodes takes 0.28 s as records and 0.05 s as families.
  Worth doing when a generator cannot write families. Profile the record path first.
- **A smaller, faster stored form for models written as records.** The stored form keeps each record's places and
  declarations, so it can be much larger than its YAML: 6.8 MB for 0.3 MB of YAML with 4,000 links and 8,000 nodes as
  records, and 0.8 MB for the same network as families. Loading it takes longer than building the model from data
  already parsed (0.43 s against 0.28 s). Consider a more compact form when archive size or the memory needed to
  decode whole tables limits sharing.
- **Carriage by successive routing domains.** A cross-domain demand uses its source domain’s policy end to end.
  To apply different forwarding along segments, the language first needs a rule for where a demand changes
  carrier, including at a router shared by more than one domain.
- **One home for what a field depends on.** `Dependencies._expand` and `Dependencies._read_ends` in `_dependencies.py`
  have special cases by field name, such as `via` and `location` of links, beside the registry of `FIELDS.json`. A
  change to one side alone would order rules wrongly. Worth doing when one side next changes.
- **A producer's exact numbers.** `build_model` refuses a `Fraction`, which the module itself returns for exact
  amounts that are no binary64, such as 3/10 for the sum of the capacities 0.1 and 0.2 or a capacity after the loss of
  one circuit of three. A producer can write the decimal 0.3, but nothing for a third, since a text such as `1/3` is
  refused too. Worth doing when producers hand back the module's own values.
- **Weights from capacity further along the path.** A user wants a router to split traffic by the long-haul capacity
  behind each next hop. `allocation: weighted` reads only the router's own links or a written vector, so the user
  computes a value for every next hop of each such router ([weight vectors](language.md#weight-vectors)). The largest
  flow from each next hop, computed on its own, is not capacity that all of them have together: two next hops that
  meet on one link of 10 show 10 each and carry 10 in total. The language needs a named recipe that says how it counts
  shared links, and NetGraph and NetLab-Sim need the same reading of it.
- **More BGP policy in the language.** Nodes have two policies, [`ebgp_export`](language.md#what-an-as-announces) and
  [`allowas_in`](language.md#what-an-as-accepts), and each holds for all sessions of a node that it applies to,
  `ebgp_export` for eBGP only. Missing are:
  - a policy for one neighbour. An AS that announces its customers to its providers, but not one provider to another,
    also needs routes that remember where they were learned;
  - `as-override`, where a provider puts its own number in place of the customer's, so that sites with one AS number
    reach each other without `allowas_in`, and `local-as`, a different own number on one session;
  - confederations, where an AS consists of smaller ones (NetLab-Sim:BG6);
  - an announced aggregate, several AS paths of different length in use together, and a route that is withdrawn when too
    few of its next hops are alive.

  Start with one rule that a study needs and that NetLab-Sim and NetGraph can carry out.
- **An AS number that no routing reads.** `asn` on a node is accepted in silence if no domain has `routing: bgp`,
  while `ebgp_export: own` and `allowas_in: 1` are refused there because they would do nothing (`_unread_policy` in
  `_bgp.py`). A user who forgot `routing: bgp` learns nothing from `ask` either. It has to be decided whether an AS
  number is a policy or a fact about the node. Rules and selections read it (`match: {asn: 65000}`), a study can
  compare BGP with another routing on the same nodes, and timers that the routing does not read, such as
  `decision_delay`, are accepted too. A refusal would forbid the first two uses, so a warning in `Model.warnings` fits
  better. Worth doing when it misleads someone.
- **A hard drain under BGP.** With `routing: bgp`, `drain: {hard: exclude}` on a domain is refused (`a hard drain is
  unavailable under bgp`), and so is a plan or a [health policy](language.md#health-policies) that needs one. A soft
  drain by `as_path_prepend` changes only which routes BGP selects. Traffic can stay on the drained path although
  another one is free, if the other AS path is not shorter, and a node can lose its route if the longer AS path
  exceeds an `allowas_in`. A hard drain would have to guarantee that no traffic uses the element. A plan can take the
  element out with `effect: down`, but a health policy can only drain, so automation cannot isolate a router. First
  say what a hard drain is there: the sessions closed, or all routes withdrawn, and whether the node's own address
  goes too. NetGraph and NetLab-Sim must then do the same. Worth doing when a study needs automation that isolates a
  router.
- **Route reflectors.** A user wants iBGP as built in a large AS. Model derives a full mesh of sessions in each AS and
  has no field for a reflector or its clients (`_admit_sessions` in `_bgp.py` limits the mesh). Worth doing together
  with route reflection in NetLab-Sim.
- **Backup paths for LSPs.** A user wants to compare a backup LSP or fast reroute with waiting for the controller. A
  mesh has no backup field. With `switchover: true` a head moves traffic to the other live LSPs of the mesh, which are
  not laid as backups, and NetLab-Sim refuses the flag in a time question. There only the controller repairs a cut
  further along an LSP, which in the example of [tunnels in time](language.md#tunnels-in-time) takes 31,050 ms by
  default. The language must first say how a backup differs from its primary and who switches to it.
- **Several controllers in one time question.** A user wants each plane or region to have a controller with its own
  cycle. Planes that are ASes of one BGP domain have a placement of their own in each AS, but share one
  `controller_period`, `controller_delay` and phase. `ask` refuses the meshes of two domains (`Time questions use the
  meshes of one domain`, `_controller.py`). NetLab-Sim must also accept several routing domains.
- **One parameter for several fields.** A user wants to give a pod one number of planes that sets every `count` that
  depends on it. A parameter fills one dotted path, and `vars` holds one value for the whole model, so instances that
  differ repeat the number. A mismatch leaves nodes without links and reports only the warning `unpaired-link-ends`
  ([blueprints](language.md#blueprints)).
- **AS numbers by formula.** A user wants `asn` to follow a member's index, as in 65100 plus the index. A variable
  supplies a whole value and never part of one, and an index bound by a key such as `leaf[$i]` cannot be a value at
  all, so every number is listed in rules or `expand` columns ([variables](language.md#variables)). Decide whether the
  language gets arithmetic or a narrower numbering form.
- **Common ends for a demand set.** A user wants to write `source` and `destination` once for several traffic classes
  between the same places. A set refuses both fields, so every class repeats them
  ([demands](language.md#9-demands)). First say whether a member may replace an inherited end.
- **A literal dollar sign.** A user wants a tag or note such as `US$5`. A text value with `$` anywhere is read as a
  variable and refused, and there is no escape, not even through `vars`
  ([variables](language.md#variables)). The writer must emit the same escape.
- **Models over several files.** A model is one model file and its libraries of definitions; one model's records are
  not split over several files. Parked until a real use needs it.
- **Detection time per sending side.** A router can use different failure detection on different adjacencies.
  A node states one timer today. Add side facts when one study needs mixed timers on that router.
- **A failure at any moment of a maintenance plan.** An operator wants to know what one failure costs if it strikes
  while the work is under way, for every link and every moment. A case of `failures` starts at zero and lasts for the
  whole run, so a gate that checks single failures finds one already there and starts no work that needs the failed
  element's capacity. An `outages` item at a fixed time names a set with a single outcome and repeats the same cut in
  every run, so each failure and moment is a question of its own: 21 links at 36 moments of a week make 756 rows. The
  user also has to take the moments from a run without failures. Random processes, and [failures that follow a
  value](language.md#failures-that-follow-a-value) of a campaign, can differ from run to run, and each run is
  recorded, but they are samples and do not cover every link at every chosen moment. A placement with `maintenance:
  [plan]` and the same `failures` covers every state that the limits allow, with the loss after routing has settled
  and without the loss before. A time for the cases of `failures`, one or a list or the changes of the plan, would
  answer it. Also allow every case to start at time zero from the same settled, already drained state: a failure later
  in a run does not promise that the traffic has left by then. First say what the plan does after the failure: go on
  with its gates, or stop.
- **A static question after automation has reacted.** A planner wants the loss, or the largest scale, of each failure
  once health policies have drained what is sick. A static question reads no health policies. Today
  `loss_over_time` with the same `failures` gives the loss before and after the reaction, at the price of a
  simulation per failure. For one state, a script takes the broken groups from `TimeCaseResolver.broken`, drains
  them with `resolve(drains=)` and asks with `ask(base=)`. In a field of the question the drains would differ by case,
  while a request has one set for the whole study, so NetGraph changes too. Worth doing when a user needs
  `max_scale` after the reaction, or thousands of failures at once. It needs no simulator: failures stay and nothing
  is released, so the sick groups react once, in their order and within the limits.
- **A static question on the states that a time run visited.** An analyst wants the risk of a further failure during
  the maintenance that a run carried out, each state weighted by how long it lasted. Today a gate checks the failures
  of its questions before a task starts, and a placement with `maintenance: [plan]` asks about every state that the
  limits allow, not about those that occurred. For a report, a script rebuilds the states from the run's events, takes
  the offers from `Request.demand_timeline`, asks on each state with `ask(base=, at=)` and weights the answers by
  time. Worth doing when a user needs that risk as a standard report.
- **A phase of maintenance that begins when the traffic has left.** An operator wants a drained router to go down only
  after its tunnels have moved. A phase begins at a written time (`after`). Today write `after` as at least the longest
  time the controller needs, by the rule in [tunnels in time](language.md#tunnels-in-time); a run with
  `drain: soft` alone and recorded loads shows when the traffic leaves. Against that rule a condition saves half a
  controller period per task on average. It would keep a router up when the controller is silent, misses the drain
  or finds no path. Worth doing when a study needs those cases. First say what counts as gone (transit traffic and
  installed tunnels, not traffic to the router itself), what happens when it never goes, and which instant a gate
  forecasts. `duration` would then count from the moment the router goes down, and NetLab-Sim must wake work when loads
  change.
- **Physical elements that require others.** [`requires`](language.md#what-a-node-requires) exists on nodes only, so
  an amplifier hut with two power feeds cannot be written: it stays up when both have failed, and so do the cables
  through it. One feed can be written today, because a place fails with what holds it, and routers in the hut can each
  state the feeds. Nodes read their feeds once, after all physical consequences. With `requires` on physical elements
  a feed can itself depend on a place, so the consequences need an order and a refusal of circles, and drains, health
  policies and limits that count only some causes must follow the same rule. Worth doing when a study has cable
  systems or sites with redundant power.
- **Refusals on the way to a time question that say what to do.** `time_question_refusal` tells why no time question
  can follow a case of a placement. Most of its messages only say what is wrong: `A time question has no scale` (for a
  placement whose `scale` is not 1), `A time question cannot follow a placement with maintenance` (also `at` and
  `forwarding`), `Time questions cannot use exclude on demand 'd'`, `NetLab-Sim does not implement pinned for this
  scope`. For the first, the remedy is to multiply the scales of the demands by the factor. An author who writes
  `scale` on a `loss_over_time` question meets another refusal when the model is read: it says to remove the field or
  change the question type, and not that removing it changes the traffic. The refusal of a dropped domain names what
  to write instead (`check_drop_target` in `_time.py`). Do the same for the others with the next change of these
  messages, and where nothing helps, say that.
- **Mixed repair times and random drops.** Repairs can be of two kinds, automatic and manual, with very different
  times, while `time_to_repair` has one distribution. Model a mixture when measurements distinguish the two.
  `random_failures` only takes elements down, since it has no `effect`. A case of `failures` can drop traffic from
  time zero, and a failure that follows a value of a campaign can start to do so later, but no process that repeats
  can.
- **More kinds of uncertain demand.** A drawn `scale` multiplies one demand or one set. Whole matrices of past
  forecast errors would also keep how traffic shifts between pairs. `distributed_te`, computed `wcmp_controller`,
  optimized weights and paths by free capacity need a rule for the demand they were computed for, and several meshes
  with `headroom` need a rule for which takes the spare capacity first. Add them when a study needs them.
- **Forwarding tables as an output.** `forwarding_records` writes tables from the answer of a replay only. NetGraph
  can keep a computed installation in memory (`Outputs.forwarding`, for Python). Support its export when a solver can
  supply it in the model's recorded-table format.
- **Open modelling choices.** The language refuses each of these today. An extension needs a rule first.
  - a variable in a parameter's path (`'rack[$k].sw.attrs.role'`): the instance's own number, or every member;
  - a counting form over a family made by both a column and a `count`: numbered within each row, or across rows;
  - a carrier alongside a separate set of circuits on the same link. A `via` map already assigns counts to carriers;
  - a selection inside an entry of `segments`: waits for a case that needs it;
  - group labels equal as text but of two types (`2` and `'2'`): one group or two;
  - a rule that meets only some of the links a holder makes of its own: refused, or the view gains a place for those
    links' own facts;
  - a held link whose ends lie inside two links of its holder: refused, or held by each and counted in each sum;
  - rules over wildcard populations that may meet (`*/p` beside `y/*`): read by the pattern as a cycle, or by the
    names the model declares;
  - a null where it states nothing (`attrs: {note: null}`): refused everywhere, or read outside the model view;
  - YAML's merge key `<<`: refused, or read as YAML 1.1's merge;
  - an index that is not whole (`vars: [{i: [2.5]}]`): refused, or written as text;
  - one `expand` stated in two declarations with different columns: one whole value, or merged column by column;
  - a negative capacity, rate or length, or a metric that is not whole: refused, or given a specific interpretation;
  - a carrier's own capacity as a limit on what runs over it: no field yet;
  - capacities by the reach of an optic, such as 400 up to 500 km and 200 beyond: no field;
  - protection groups that switch between named carriers when one fails: no field.
