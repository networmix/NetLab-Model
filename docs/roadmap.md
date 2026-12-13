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
| M-2 | Multiply the rate, demand scale and question scale exactly in recorded-table replays and round their product up once to whole units. Document the arithmetic. | NetGraph:NG-3, NetGraph:NG-4 (paired) | [Units](language.md#16-units) | implemented | [Replay tests](../tests/test_replay_pairs.py) |
| M-3 | Share a demand tree between replay and request construction. Represent group splitting and flow endpoints in the request. | M-2, NetGraph:NG-6, NetGraph:NG-7 (paired) | [Request records](results.md#asking-a-question) | implemented | [Replay and tree tests](../tests/test_replay_pairs.py) |
| M-4 | Resolve routes, supports, weights, forwarding groups and the routing domain into request records, with effective metrics for the chosen forwarding. | M-3, NetGraph:NG-8 (paired) | [Forwarding syntax](language.md#8-domains-and-routing) | implemented | [Forwarding request tests](../tests/test_language_l3.py) |
| M-5 | Accept a literal question scale, multiplied by the demand scale. Allow `group_by` on `max_flow` ends to answer a matrix of group pairs. | NetGraph:NG-9 | ready ([question syntax](language.md#11-questions)) | implemented | [Scale and grouped request tests](../tests/test_placement_requests.py). |
| M-6 | Draw and resolve study cases in `ask` with exact thresholds and a stream keyed by seed and draw index, retaining counts and first traces. Keep partial-circuit changes on the cases after drawing. | M-1 | not needed | implemented | [Failure studies](language.md#10-failures-and-maintenance), [sampler tests](../tests/test_failure_consequences.py), [seed tests](../tests/test_time_cases.py) |
| M-7 | Install and develop the module without engine dependencies. Run model questions with NetGraph. M-8 moved recorded-table replay to NetGraph. Remove the case-zero projections `Study.outputs` and `ResultStudy.outputs`. | NetGraph:NG-13 | not needed | implemented | [Installation and first model](../README.md), [study outputs](results.md#a-study), [engine-free import test](../tests/test_model.py), [replay tests](../tests/test_replay_capacity.py) |
| M-8 | Hand recorded tables to NetGraph's replay through the public plan `Request.replays`. Use floored available capacity for capture admission and target delivery in the solver, and refuse a positive capacity below one quantum. Retire the module’s table replay and its `release-1` refusal of contending rows of one priority. | NetGraph:NG-14, NetGraph:NG-15 (paired) | ready ([recorded forwarding tables](language.md#15-recorded-forwarding-tables), [request records](results.md#for-solver-front-ends)) | implemented | [Replay plan tests](../tests/test_replay_plan.py), [table handover and replay tests](../tests/test_replay_capacity.py) |
| M-9 | Build and select named link holders when the holder or its held links have end selections that use `match`, at any depth. Failing the holder fails all its wires. | – | ready ([link holders](language.md#5-links-that-hold-links), [failure sets](language.md#10-failures-and-maintenance)) | implemented | [Link holder selection tests](../tests/test_link_holder_selection.py) |
| M-10 | Bind time questions, timed maintenance and outages. Draw element failure processes and resolve the active case. Read, attach and export typed time results. | M-1, M-6 | ready ([time language](language.md#19-time-questions), [results](results.md#time-answers)) | implemented | [Question binding](../tests/test_time_questions.py), [time tables](../tests/test_time_results.py), [processes and cases](../tests/test_time_cases.py), [time export](../tests/test_answers_document.py) |
| M-11 | Own the shared `netlab-answers/2` format. Keep pool entrances distinct by destination tail and choose recorded replays from the request. Check time results at attachment against the export contract. Read the complete document and judge successful eligible placements. Write a source case one way in static and time answers: consequences as targets and causes as `{failure, effect, element}`, with the module writing a time run's case from its plan. | M-1, M-10 | ready ([answers documents](results.md#answers-documents)) | implemented | [Schema](../src/netlab_model/ANSWERS.json), [round trips and replay](../tests/test_answers_document.py), [time attachment contract](../tests/test_answers_boundary.py), [one source case in both answers](../tests/test_answers_causes.py) |
| M-12 | Ask a static gate question on a time run's state with `ask(..., base=)`, resolving its failures with the state's causes and numbering its cases by cause. A base belongs to the model it was resolved on, physical records included. Locate a refusal before any case in the model or the table read, and accept only the based `ask` of the named question as gate evidence. Draw a drawn question with the seed its model writes and state it in the answer; `Model.with_seed` gives a model with another seed. Bind a base's drains to the tasks and mitigations it was resolved with. | M-10, M-11 | ready ([gates on a run's state](language.md#maintenance-in-time), [asking a question](results.md#asking-a-question)) | implemented | [Based asks and gate evidence](../tests/test_ask_base.py), [seeds](../tests/test_with_seed.py) |
| M-13 | Read repeated physical records into columns with shared paths. Resolve independent references once and publish them as their inputs become available. Batch rules that name a wire and its ends. Keep rule assignments and their source places when another field becomes ready. | – | [Model tables](results.md#the-models-tables) | implemented | [Record columns](../tests/test_flat_records.py), [rule assignments](../tests/test_relation_publication.py), [physical publication](../tests/test_physical_publication.py), [wire selection](../tests/test_link_holder_selection.py), [build outcomes](../tests/test_build_corpus.py) and [large network checks](../workloads/README.md#checking-a-large-model-build). |
| M-14 | Read the captured bytes or text of a tool's own YAML inputs under the model's reading rules: plain data, the place of every value under the name given, and any part as a document of its own. Build a model from a part, placed at its file's lines, keeping the bytes as its source. | – | ready ([a tool's own files](results.md#a-tools-own-files)) | implemented | [Reading tests](../tests/test_document_reading.py) |
| M-15 | Let a demand or demand set name the nodes, links and directions its paths must not use, united over sets and rules and resolved after them; apply it under every computed routing and to max_flow; refuse an excluded own end, a pinned route or support through an excluded element, a computed wcmp_controller and time questions; check recorded tables on their rows. Release as 0.3.0. | NetGraph:NG-16 (paired) | ready ([exclusions](language.md#keeping-traffic-off-named-paths), [request records](results.md#for-solver-front-ends)) | partly implemented | [The field, its contributions, the request columns, the `ask` refusals and the recorded-table check](../tests/test_exclusions.py); routing under an exclusion and the 0.3.0 release wait for NetGraph:NG-16. |
| M-16 | Read propagation delay from the physical network and judge placement against a used-path delay bound. | M-1 | ready ([propagation delay](language.md#propagation-delay), [delay bound](language.md#delay-bound), [solver records](results.md#for-solver-front-ends)) | implemented | [Propagation tests](../tests/test_delay.py) and [placement bound tests](../tests/test_delay_bounds.py). |
| M-17 | State a largest-scale answer's grid (`resolution`, `up_to`) and a time run's `quiet_time` on the question. Give components public read-only operations for what they read: `model_document`, `Model.vars`, `Model.sources`, `Results.sources`, `Model.places`, `failure_policy`, `address_order`, `task_order`, `routing_mask`. Refuse retired names as unknown ones, a static result off the fixed quantum, a failed case without one typed diagnostic, and a row selector that is not a whole row number. | – | ready ([questions](language.md#11-questions), [time questions](language.md#19-time-questions), [the calls](results.md#the-calls)) | implemented | [Scale grid](../tests/test_scale_grid.py), [quiet time](../tests/test_quiet_time.py), [read-only operations](../tests/test_model_reads.py), [result quantum](../tests/test_result_quantum.py), [case failures](../tests/test_result_failures.py), [row selectors](../tests/test_row_selectors.py), [exports](../tests/test_public_surface.py) |

## Deferred

Not scheduled. One entry per item: what it is, and why it is not scheduled or what would make it worth doing.

- **Change a built model without building it again.** A step that changes a few values (link capacities, a
  demand set) gets the same model as `build_model` on the edited document, re-checking only what the change
  reaches. On a large network after the one-pass build this saves about 20 s of a 2.5-minute chain, while
  skipping a computation safely needs every input of every check: a place change on a parent can refuse an
  unchanged child, and an inserted node renumbers the ends of an unchanged link. Worth doing when build time
  dominates again after sharing unchanged steps and running independent designs in parallel; start with one
  operation whose inputs are passed explicitly, such as a capacity change.
- **A failure process event's cause.** A time event's bare `cause` string names the failure record for a run's
  initial failure (`"cause": "cut"`) but the element's own address for a failure process (`"cause": "ab"` on
  link `ab`). A reader tells them apart only by the event's kind and the question. Give a process event a form of
  its own when a reader needs to group events by cause.
- **One group-expansion rule for static and time questions.** A static question expands failure groups for a
  whole failure policy (`expand_groups`); a time question applies each fault's own rule, so a study pick and a
  fixed outage active at zero can differ. Then a time case can match no static case of the same picks. With links
  `ab`, `bc` in group `left` and `main`, `extra` in group `right`, the time study `leftCut` (`links: ab`,
  `expand_groups: true`) under the fixed outage `rightCut` (`links: main`) over the whole run takes `ab`, `bc` and
  `main` down. A static mode `[leftCut, rightCut]` takes `ab` and `main` down without expansion and `ab`, `bc`,
  `extra` and `main` with it; both list the same two causes. Worth doing when readers join mixed-expansion time
  runs to static cases; the language must first say how a static policy states a rule per pick.
- **Typed causes in `Cases.causes`.** The Python `Cases.causes` gives `(failure, text)` pairs such as
  `("cut", "up (m[1], s) from s")`, without the effect or the element's kind; `Cases.cause_rows` keeps both.
  NetLab and this module's tests read the pairs, so aligning them with the document's cause record changes
  NetLab too. Worth doing when a Python reader needs the effect of a merged case's causes.

- **Task subjects in detached time answers.** Check that every task event names a task, and that it names
  the run's task when the context takes a task alone. The model-backed writer checks both already. A hand-edited
  detached file can still mislabel an event without changing its measured intervals.

- **Violation order within one case.** Have the detached answers reader check the order of the violations
  for each case. The writer already emits the order defined under [Bounds and the verdict](language.md#12-bounds-and-the-verdict).
  Swapping loss and utilization witnesses for the same case changes their display order, not the values or verdict.

- **A value's origin through rules, variables, map keys and save/load.** Keep the file place or API
  argument that supplied each value, tracking a map key separately from its value. This is deferred
  because it changes how values are read, substituted, stored in columns and saved, while the
  known defects affect refusal diagnostics only. A rule that assigns the maintenance list
  `[fix, missing]` gets a refusal at the start of the list instead of at `missing`. If a
  `with_vars` replacement supplied the missing name, the refusal still points at YAML, even after
  save/load. For `maintenance: {missing: $plan}` the unknown name is the literal YAML key. The
  refusal marks the plan value's place, or gives no file place if the caller replaces the plan.
  A list `[$first, fix]` is valid with `first: other`. Replacing `first` with `fix` through
  `with_vars` creates a duplicate, but the refusal points at the unchanged second item instead
  of identifying the argument.
- **Transit-only node drain.** Keep a node reachable at its normal address cost and remove it from transit, as
  with IS-IS overload. Not needed as a maintenance policy today.
- **Hardware checks.** Check link capacity against the lower rating of the two installed optics. A 10-unit link
  with optics rated 8 and 12 exceeds the 8-unit rating. Check total attached capacity against the platform rating.
  Two active 6-unit links exceed a 10-unit platform's capacity. Check the active optics' port usage against the
  platform's port count. Two one-port optics exceed a one-port platform. The modelling statement must first give
  `ports` and `power_space` a rule.
- **Faster reading of models written as records.** A fabric written as tens of thousands of link records reads
  many times slower than the same fabric written as families and blocks because each record is composed and checked
  on its own. This is worth doing when producers emit records, for example a generator that cannot write blocks.
  Profile the record path first.
- **A smaller, faster stored form for models written as records.** The stored form keeps each record's places and
  declarations, so it can be much larger than its YAML. On the measured fabric it loads in about half the read's
  time and uses about 1.7 times the peak memory of the read. It does not load within a second. This is worth
  doing when stored models are kept or shared at that size.
- **Carriage by successive routing domains.** A cross-domain demand uses its source domain’s policy end to end.
  To apply different forwarding along segments, the language first needs a rule for where a demand changes
  carrier, including at a router shared by more than one domain.
- **One home for rules the module keeps twice.** Each pair agrees today and would part only through a change to one
  side: the order of indices (`_grammar.address_order` and `_members.coordinate_key`); dependency special cases by
  field name beside the registry (`Dependencies._read` and `Dependencies._read_ends` in `_dependencies.py`); a role
  decided by an entry name's prefix (`_schema.effective_required` and `_schema.possible_effective_required`). Worth
  doing when one side next changes.
- **A producer's exact numbers.** `build_model` refuses a `Fraction`, which the module itself returns for amounts
  that are no binary64 (a capacity from circuits). A producer writes the decimal instead. Worth doing when producers
  hand back the module's own values.
- **Models over several files.** A model is one model file and its libraries of definitions; one model's records are
  not split over several files. Parked until a real use needs it.
- **Detection time per sending side.** A router can use different failure detection on different adjacencies.
  A node states one timer today. Add side facts when one study needs mixed timers on that router.
- **A settled maintenance state at the start of a time study.** The current list form starts the plan at zero.
  Add an initial plan-state form when the planner needs to apply every failure case to the already drained network.
- **Mixed repair times and random drops.** Repair may have distinct automatic and manual populations. Model a
  mixture when measurements distinguish them. Renewal faults currently take their element down, not drop traffic.
- **Forwarding tables as an output.**
  NetGraph publishes no per-router split tables, and a replay records the module's own (`forwarding_records`). Worth
  doing when the engine publishes its tables.
- **The language's open choices that release 1 refuses.** Each form below is refused with a message that says what to
  write instead, until the maintainer chooses its meaning:
  - a variable in a parameter's path (`'rack[$k].sw.attrs.role'`): the instance's own number, or every member;
  - a counting form over a family made by both a column and a `count`: numbered within each row, or across rows;
  - a stated `length` beside a different or unknown sum of its segments: the two must agree, or the stated length is
    the element's own;
  - a link writing both `via` and `circuits`: refused as two ways of saying one thing, or the link runs over both;
  - a selection inside an entry of `segments`: waits for a case that needs it;
  - group labels equal as text but of two types (`2` and `'2'`): one group, as NetGraph's text labels, or two;
  - a rule meeting only some of the links a holder makes of its own: refused, or the view gains a place for those
    links' own facts;
  - a held link whose ends lie inside two links of its holder: refused, or held by each and counted in each sum;
  - rules over wildcard populations that may meet (`*/p` beside `y/*`): read by the pattern as a cycle, or by the
    names the model declares;
  - a null where it states nothing (`attrs: {note: null}`): refused everywhere, or read outside the model view;
  - YAML's merge key `<<`: refused, or read as YAML 1.1's merge;
  - an index that is not whole (`vars: [{i: [2.5]}]`): refused, or written as text;
  - one `expand` stated in two declarations with different columns: one whole value, or merged column by column;
  - a negative capacity, rate or length, or a metric that is not whole: refused, or any number NetGraph accepts;
  - a carrier's own capacity as a limit on what runs over it: no field yet;
  - capacities at the rates a component's reach holds: no field;
  - protection groups that can switch between explicitly named carriers when one fails.
