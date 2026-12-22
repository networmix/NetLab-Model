# Time load series

**This page is a design for maintainers.** The [roadmap](../roadmap.md) records the state of NetLab-Model's part under
M-18. What time answers hold today is described in [Time answers](../results.md#time-answers).

A time load series records how much traffic each selected direction of a link carried, and how much capacity it had,
over every covered moment of a time run. NetLab-Sim measures it, NetLab-Model defines and checks its form, and NetLab
stores and shows it. This page is the contract the three share.

The limits on a series' size are not chosen yet. They will come from measurements (see [Size limit](#size-limit)).

## Why a series

An engineer looks at a finished time run, picks a moment and asks: how much went from A to C over this link, and how
full was it? The engineer picks the moment after the run, so the answer must already hold every moment.

The other readings do not answer this. `delivery` gives rates by demand, not by link. `peak` gives one maximum and the
directions that reached it first. `tables_at` gives forwarding tables at offsets chosen before the run. A static
placement has no time.

A series gives the total on a direction. It cannot show the route of one demand or that demand's share of the total.

## Terms

| Term | Meaning |
| --- | --- |
| direction | one sending side of one wire, identified by the addresses `link`, `from` and `to` |
| `value` | the traffic rate that passed in that direction, in whole quanta times `q` |
| `capacity` | the capacity in force in that direction, after failures and after rounding down to whole quanta, times `q` |
| `load_basis: traffic` | both amounts use the basis of the model's demand rates, as placement loads and `peak` do |
| coverage | the measured part of the run, `run.covered`, written `[0, c)` |
| roster | the ordered list of a study's selected directions |

`value` and `capacity` are in the run's `rate_unit`. The volume over an interval is `value` times its length.

`value` is payload: it leaves out packet headers. A direction of capacity 10 Gb/s that carries 10 Gb/s of payload is
100% used, even if the rate with headers is 10.34 Gb/s. The rate with headers is not part of the series. It is a
floating-point amount that depends on each hop's encapsulation.

### Identity of a direction

All three addresses are always written, with the indices of concrete members. The reverse side, another pair of ends
under the same link address and a parallel link each have their own key. Directions are sorted by `address_order` of
`link`, then `from`, then `to`.

A reading is identified by the model and document digests, the question, the study, the run's context (the case, its
occurrence or control mark, and the task where one applies), the scope and the direction. Scopes are never added
together.

## Selecting directions

One field selects the series: `loads: bool | tuple[str, ...] = False`. It is added to `netlab_sim.frontend.Outputs`
and to `netlab.TimeSelection`. It chooses which results to keep, so it exists only in the Python API. The YAML
language, `loss_over_time`, `ask` and `TimeRequest` gain no setting. The solver call receives the `Request` and the
`Outputs`.

| `loads` | Selects |
| --- | --- |
| `False` | nothing; no series is collected |
| `True` | every wire, both sides |
| `("A-C", "pair/parallel[2]")` | both sides of every wire whose `link` address is listed |

- A listed address is the exact address of a link row. For a record with `count` it includes the member's index. The
  record's address without an index is refused and never expanded into its members.
- JSON transport writes the tuple as an array of strings.
- These are refused before the simulation, naming the address where there is one: an empty tuple, a value of another
  type, a repeated address, an unknown name, an address that does not resolve, and an ambiguous key.
- `True` on a network without wires is valid and gives an empty roster.
- Each time question's selection is checked separately.

NetLab-Model binds the selection to `Request.network` through `link_rows`, `a`, `b`, `leaves` and `routing_domains`.
The network must have one unambiguous routing domain that covers its routers. Otherwise the selection is refused. A
failure domain is never used in its place. NetLab-Sim's own limits on supported routing still apply.

## What an interval means

An interval `[start, end)` has positive length and is in the run's `time_unit`. At `start`, all events of that instant
have taken effect. `end` belongs to the next covered interval. Neighbouring intervals of one direction with the same
`value` and `capacity` are merged. Events stay in `events`, and a table capture never splits an interval.

### Traffic

`value` includes the traffic of every demand leaf in the scope, after sharing by priority: lower priority numbers
first, then NetLab-Sim's whole-unit sharing within one priority. Two offers of 8 on a capacity of 10 give `value` 10,
whether they pass as 5 + 5 or as 8 + 2. The shares cannot be recovered from the total.

Traffic lost later on its path still counts on the directions it already crossed. A demand whose own end failed is
excused and sends nothing. Runs that NetLab-Sim refuses today stay refused: controlled admission that binds, and loop
shares that cannot be assigned unambiguously.

### Capacity, failures and drains

| State of the direction | `value` | `capacity` |
| --- | --- | --- |
| wire failed, from the instant of failure, also before detection | 0 | 0 |
| wire partly failed | what passed | what remains |
| traffic dropped while the carrier stays up | 0 | unchanged, may be positive |
| hard-drained | 0 | unchanged: a drain is not a failure |
| configured with capacity 0 | 0 | 0 over the whole coverage, even if the reverse side has capacity |

A hard-drained direction of capacity 11 reads `(0, 11)`. If its wire also fails, it reads `(0, 0)`. A carrier failure
of one side alone is not supported and stays refused.

Utilization is `value / capacity` when `capacity` is positive. With `capacity` 0 there is no utilization. The reading
gives the reason instead, and the direction takes no part in `peak`.

A view may also show the share of the configured capacity, under its own label, when that capacity is positive and the
units match. A direction configured at 4 with 2 remaining and 2 carried is 100% used, and carries 50% of its configured
capacity.

### Forwarding loops

While routers disagree during convergence, traffic can return to a router it already visited. NetLab-Sim charges the
direction that closes the loop once and then counts that share as lost. Other shares continue. In a real network the
returned traffic could go round again. During a loop, `value` is therefore a **lower bound** on the load with repeated
passes. It is exact for NetLab-Sim's rule and does not predict a network with queues.

For example, B sends 10 to D in a diamond of links of capacity 11. Link B–D fails at 0. B installs its new route at
50 ms and sends all 10 to A. A still splits evenly between B and C until 200 ms. On `[50, 200)` ms the series reads 10
from B to A and 5 from A to B, and the returned 5 are lost at B. If the returned traffic kept circulating and capacity
set no limit, B would try to send 10 + 5 + 2.5 + … = 20.

Each `loop_intervals` entry is a `[start, end]` pair in the run's time unit. The list says when this happens in the
scope: the union of the half-open intervals in which at least one share has a positive loss with cause `LOOP`. It is
computed even when `delivery` is not requested. A view marks these periods in readings and on charts. The mark says
that the scope had a loop. It does not prove that the selected link was in it.

### Coverage

The intervals of every selected direction cover exactly `run.covered = [0, c)`, with no gap. A direction that carried
nothing has an interval with `value` 0. The horizon itself is excluded.

| Run status | Coverage |
| --- | --- |
| `converged`, `deadline_exceeded` | `c` is the horizon |
| `budget_exceeded`, `gate_refused` | `c` is the instant that was not completed |
| `incomplete_baseline` | `c = 0` |

With `c = 0` the roster stays and every interval list is empty. Outside coverage, a reading gives the boundary and the
reason the run stopped. An interrupted job that published no answer has no readings.

## Form in the answer

`TimeStudy` holds `load_basis` and `scopes[]`, which gives the roster once. Each `TimeRunResult` holds `loads[]` in the
same scope order. `loads[i].directions[j]` holds the intervals of `scopes[i].directions[j]`: the position is the key,
and the addresses are not repeated. Only the scope's identifier is written again. Each array has exactly one scope for
now. The arrays leave room for more without another format.

This example selects link `A-C` in a run that covers `[0, 100)` ms. An even split sends 5 over A–C until 50 ms, when
router A installs its new route and sends all 10 there. Other fields of the answer are left out.

```json
{
  "load_basis": "traffic",
  "scopes": [{
    "scope": {"kind": "domain", "address": "net"},
    "directions": [
      {"link": "A-C", "from": "A", "to": "C"},
      {"link": "A-C", "from": "C", "to": "A"}
    ]
  }],
  "runs": [{
    "loads": [{
      "scope": {"kind": "domain", "address": "net"},
      "directions": [
        {"intervals": [[0, 50, 5, 11], [50, 100, 10, 11]]},
        {"intervals": [[0, 100, 0, 11]]}
      ],
      "loop_intervals": []
    }]
  }]
}
```

An interval row is always `[start, end, value, capacity]`. Python gives these named access, as integers and `Fraction`
values. The document writes integers, and other amounts as canonical fraction text. An empty roster has empty
`directions` arrays in both places. When no series is collected, the new fields are absent.

The roster belongs to the study, so a run's series is read together with it. `TimeRunResult.record()` alone is not a
self-contained export of a series.

### Checks

NetLab-Model checks a series when it attaches a result, projects answers and reads a document:

- the fields are present on all studies and runs of the question, or on none;
- the load basis, the units and the scope, with no extra scope;
- unique direction keys in order, and arrays of matching length;
- intervals that split the coverage exactly, with no gap, no missing zero and no equal neighbours;
- `value` and `capacity` are multiples of the answer's traffic quantum `q`, with `0 ≤ value ≤ capacity`;
- loop intervals that are ordered, nonempty, merged and inside the coverage.

With the model at hand, the roster is also bound to the network's wires again, so a swapped side is refused. The caller
that made the selection compares the roster with it, also when coverage is incomplete.

A document read without its model is checked only against itself. It cannot prove what was asked for, or that the
roster is complete for the network. The run does not repeat the selection.

A reader checks losses against the recorded directions and coverage, leaves unselected directions unknown and treats
router-originated `at` rows as complete, while Sim tests check router balance and loss totals against placement
delivery before selection, even with `delivery` disabled.

## Size limit

The number of changes in a run is not known before it is simulated, so a series can outgrow what is practical to keep.
The limit is a constant of the implementation. It is chosen from measurements before the feature is turned on. The
[roadmap](../roadmap.md) says what to measure.

- The cost counts the roster, all intervals, fractions, loop intervals and service fields, summed over the question's
  studies and runs. The roster is checked before the run, and growth is checked as rows are added.
- When the limit is exceeded, collection stops, the question's collected series are released and the simulation
  continues. **None of that question's series is published**, so a missing tail cannot be read as an idle link.
- Everything else is kept: loss, downtime, requested delivery, events, peak, convergence, captures, status and
  coverage. The run's status does not change. Other questions are not affected.
- In the API, `loads` then gives a diagnostic instead of data. It has `reason="size_limit"`, the name, value and unit
  of the limit, the coordinates of the question and of the place where the limit was exceeded, and the advice to list
  fewer links. If the roster alone exceeds the limit, only the coordinates known by then are given.

A damaged record is refused on reading. A later writer's limit never turns a correct older record into a partial
series.

## Format versions

The version is chosen separately for each document and for the record that holds it, by what was published.

| Published | NetLab-Model document | NetLab record |
| --- | --- | --- |
| no time series: static answers only, collection off, or the limit exceeded for every question that asked | `netlab-answers/2` | `netlab-run/3` |
| at least one question with a series and no loss readings | `netlab-answers/3` | `netlab-run/4` for NetLab versions that publish it |
| at least one question with a series that includes loss readings, even if its `loss` array is empty | `netlab-answers/4` | requires NetLab support for the updated answers document |

A document with series may also hold answers without a series. Readers accept the older versions and published
documents keep their original format. See [the results reference](../results.md#answers-documents) for the loss rows.

### Keeping the reason when there is no series

The `netlab-answers/2` schema is closed, so the document cannot say why a series is absent. The diagnostic travels
beside it:

- Python returns the diagnostic together with the publication's result.
- NetLab stores it in the record's `provenance.loads`, by question, with the original selection and the link to the
  document. The record's integrity check covers it.
- A `/3` record of a run that asked for loads always keeps the selection in `provenance.loads.selection`, also when
  no time question was answered. The diagnostics are beside it in `provenance.loads.questions`, by question, and may
  be empty. Without `provenance.loads`, a `/3` record did not ask for loads. `settings.time_outputs` keeps its earlier
  form in `/3`. A `/4` record holds the selection in `settings.time_outputs.loads`, and has `provenance.loads` only
  when a question exceeded the limit.
- A `/3` record with a diagnostic also sets `reuse_refusal`, because the reuse key does not cover the selection.
- The record does not store the advice. It is constant text that `LoadSizeLimit` gives on reading.
- A record that has both a series and a refusal for one question is refused on reading.

For a question without a series, a standalone answers document does not establish why. Report the
reason as unknown unless accompanying metadata establishes it.

## Reading a series

A reading at offset `t` has one of these outcomes: `observed` (0 included), `not_requested`, `not_selected`,
`outside_coverage`, `size_limit`, no answer, or an old format that does not say. A series is never derived from
`delivery`, a static answer, `peak` or `tables_at`. The user interface gets its data through the Python API.

### A larger roster answers a smaller request

When NetLab checks whether a stored record is enough for a request, the stored roster may be larger than the request.
It is enough if the same question, study and run hold every requested direction. For `True`, the roster is checked
against the whole model. A larger roster does not extend coverage, and a size-limit diagnostic does not satisfy a
request for readings. An exact check of a record's origin still requires the same selection.

### Timeline

By default NetLab's `timeline_view` gives the availability, coverage, scope, units and counts of the series. For a
selected direction it returns **the whole series** and the loop marks, if the complete view fits within
`_TIMELINE_BYTES`. Otherwise the view is refused, naming the size limit, and the record stays intact. Outer limits of
the inspector that calls the view still apply. Paging and cursors are deferred.

## Who does what

| Component | Duties |
| --- | --- |
| NetLab-Model | Bind the selection to the network. Define the form of the roster and the series, and check them. Read and write answers versions 2 through 4. Carry the size-limit diagnostic with the live answer, outside the document. M-18 names the public operation that binds a selection and the carrier of the diagnostic, and has both reviewed before the implementation starts. |
| NetLab-Sim | Add `Outputs.loads`. In `measure`, before replacing the report, iterate `model.directions(interval_state, all_wires=True)`. Filter by the bound keys. Read `carried` and `capacity` from the report, applying `Wire.present` in the wire's endpoint order. Record `(0, 0)` for an absent side: one configured with capacity 0, whatever the report gives for it. Derive loop intervals from positive `LOOP` losses in the placement report, even when `delivery` is off. Create no events and keep no earlier network states for this. Use the same placement and ordinary measurement whether collection is requested or omitted. |
| NetLab | Carry `loads` through the `TimeSelection` mapping, `Outputs` normalization, settings transport, `run`, `ModelJob`, study plans, publication and reading. In `read_run`, check the version, settings, digests, coordinates and roster. Store the diagnostic. Give the same values and states through `TimeRun.loads` from a live answer and from a record, also without NetLab-Sim installed. Show the series in the Timeline. |

## Acceptance

Check these paths: `run`, `run_jobs`, `attach`, `project_answers`, `read_answers`, `read_run` without NetLab-Sim, and
`timeline_view`.

- **Reference case.** A diamond with demand A→D of 10, capacities 11, detection and SPF timers 0, FIB timer 50 ms and no
  local repair. Without a failure, A–B, A–C, B–D and C–D carry 5 each. If B–D fails at 0, they carry 5, 5, 0 and 5 on
  `[0, 50)`, then 0, 10, 0 and 10 on `[50, 100)`. The reverse directions carry 0. The loss is 5 × 50 = 250 rate units
  × ms.
- **Parallel links.** Demand 150 splits 75 and 75 over two parallel links. When the first is cut, they carry 0 and 75
  until the new route is installed, then 0 and min(150, 100) = 100. An unrelated direction with a load of 30 does not
  change.
- **Equal models.** A flat model and the same model written with blueprints agree on every key, boundary and amount.
  Their origin is checked separately.
- **Values.** Readings at 49, 50 and 100 ms; `q = 1/2`; both sides; priorities; partial capacity; a hard drain of a
  direction; a side configured at 0 whose reverse side has capacity; a drop with the carrier up; a loop with `delivery`
  off.
- **Coverage.** Empty coverage, and a run stopped before 50 ms.
- **Refusals.** A changed roster, array length, version, selection, unit, boundary or diagnostic; an empty tuple.
- **Reuse.** A roster strictly larger than the request is enough; a smaller one is not.
- **Size limit.** The limit itself; exceeding it in the middle of the last run; other questions unaffected.
- **Versions.** Documents and records that mix answers with and without a series; reading by an earlier client.
- **Views.** A view that is too large is refused. Static cases, Compare and Compare with time are checked separately.

## Rejected alternatives

**Samples at a regular step.** A step of 100 ms misses a 50 ms gap that falls between two samples, and the number of
samples grows with the horizon even when nothing changes. Offsets listed before the run do not let the reader pick a
moment afterwards. A chart can still summarize the exact series by window, if it states the coverage, minimum, maximum
and time-weighted mean.

**The roster in every run.** Addresses, not amounts, take most of the space when runs are short. For a national
backbone of 6,766 directions, the roster takes about 1.27 MB of JSON and one interval per direction about 0.20 MB.
Twelve such runs take about 3.7 MB with one roster and 17.7 MB with a roster in each. The price is that a reader must
check the order and the array lengths before it matches by position. These sizes use real addresses and synthetic
intervals. They are not measurements of a run.

**A new version for every answer.** It would make static answers and time answers without a series unreadable to
existing readers for no gain. A new version whenever a series was requested would keep the size-limit reason inside the
document, but existing readers could not open that run's other results. The chosen rule keeps those results readable.
Its price is the diagnostic outside the document.
