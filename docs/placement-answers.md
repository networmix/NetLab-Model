# Computed placement answers

This page describes how a `netlab-answers/10` document stores the answer to a `placement` question that a solver
computed. The rest of the document, and the answers to replays, capacity, scale and time questions, are described under
[Answers documents](results.md#answers-documents).

Most cases of a failure study differ from the healthy network in a few readings only. The document therefore stores the
readings of a case in columns, and a column that equals that of case 0 is written as a reference to it. To read a case
as ordinary rows, use [`unfold_case`](#read-a-case-in-python).

## The registry of a study

The `result` of such an answer has `kind: placement`, and each of its studies has a `registry` and its `cases`. Case 0
is the control: the state in which the study starts, without the failures that it adds. It can itself have losses or
work in force, and its calculation can fail.

The registry gives the order of the columns. `demands` lists the addresses of the demands, and `leaves` the leaves with
the `demand`, `expansion`, `sources` and `destinations` of each. `scopes` lists the forwarding scopes by kind and
address, and `scope_of` has for each demand the position of its scope in that list.

## The readings of a case

`readings` has a key for every reading that a placement can have, also for those that were not kept. The first part of
the name says what a column has an entry for:

| Name | One entry for |
| --- | --- |
| `demand.…`, such as `demand.delivered_units` | each demand of the registry |
| `leaf.…`, such as `leaf.offered_units` | each leaf of the registry |
| `delivery.…`, such as `delivery.admitted_units` | the delivery of each leaf, in the same order |
| `case.…`, such as `case.fullest` | the case as a whole, so the column has one entry |

The value of a reading has one of these forms:

| Value | Meaning |
| --- | --- |
| `{"values": [...]}` | the whole column, zeros included |
| `"control"` | the column is that of case 0, which then has its own `values`. A column equal to it is always written so |
| `{"unavailable": "not_recorded"}` | the run did not keep this reading. An entry of a column can say the same for one leaf |
| `{"unavailable": "failed"}` | the calculation of the case failed. Then every reading says so, and `failed` has the diagnostic |

An entry that does not apply has its own reason, such as `{"unavailable": "inapplicable"}` for the plan of a leaf that
uses no tunnels.

Beside its readings, each case has its failures, causes and weight, as every [static
case](results.md#cases-and-their-causes) does, and unless it failed its `totals` and `scopes`. Amounts whose names end
in `_units` count units of the answer's `q`, and loads are in its `rate_unit`.

## Loads of selected cases

If the run kept the [loads of selected cases](results.md#loads-of-selected-cases), the study lists the numbers of these
cases in `selected_cases`, and each of them has the reading `case.selected_loads`. It has the loads of all link
directions for each scope of the registry, in that order. Directions without load are left out, and so is a link without
any. `nonzero_directions` counts those that are written, so an empty `loads` with a count of 0 says that the scope
carried nothing.

In this example, the first demand is carried by a domain and the second by a mesh, each with one leaf, and `q` is 1. The
document has more fields and readings than are shown here:

```json
{
  "registry": {
    "demands": ["east", "west"],
    "scopes": [{"kind": "domain", "address": "net"}, {"kind": "mesh", "address": "net/te"}],
    "scope_of": [0, 1]
  },
  "selected_cases": [0, 1],
  "readings": {
    "leaf.offered_units": {"values": [0, 7]},
    "delivery.requested_units": {"values": [5, 7]},
    "delivery.offered_units": {"values": [5, null]},
    "demand.delivered_units": "control",
    "case.selected_loads": {"values": [[
      {"scope": {"kind": "domain", "address": "net"}, "nonzero_directions": 0, "loads": {}},
      {"scope": {"kind": "mesh", "address": "net/te"}, "nonzero_directions": 1, "loads": {"wire": {"B": 7}}}
    ]]}
  }
}
```

The two rows of offers differ on purpose. `leaf.offered_units` is what is left after the case excused traffic: the first
leaf has lost its end and offers 0. `delivery.offered_units` belongs to the calculation, which was asked for 5 units.
Where it is recorded it equals `delivery.requested_units`, and it can be `null` where admission decides what enters. Use
`leaf.offered_units` for the offer of a case.

## Read a case in Python

`read_answers` checks the document, and `unfold_case` gives one case as dictionaries and lists that no longer depend on
it. Pass it an element of `document["answers"]` and the positions of the study and the case, both counted from 0. In
this example the question is named `placement`:

```python
from netlab_model import read_answers, unfold_case

document = read_answers("answers.json")
answer = next(row for row in document["answers"] if row["question"] == "placement")
case = unfold_case(answer, study=0, case=1)
if "failed" in case:
    print(case["failed"]["message"])
else:
    for demand in case["demands"]:
        print(demand["demand"], demand["delivered_units"])
```

An unfolded case has its demands in `demands` and its leaves in `rows`, with the readings under their names without the
first part. Those of the delivery are in the `result` of a row, so the two offers above are `row["offered_units"]` and
`row["result"]["offered_units"]`. Readings that were not kept are absent, and loads of zero stay left out.

## What the reader checks

The reader compares the columns with the registry, with each other and with the `totals` and `scopes` of the case. It
does not calculate the placement again. For the distribution of delivered traffic by path cost it checks the order of
the bins and that they add up to the delivered units. If you give the model, the question has a single leaf on
`shortest_paths` without a pool of sources, and the document has the loads of a case that loses nothing, it also compares
the total path cost with these loads and the metrics of the links.
