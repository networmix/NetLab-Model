# Computed placement answers

A `netlab-answers/10` document has an answer for each question. A computed
placement has `result.kind` equal to `placement`. Each study in that result
has its own `registry` and ordered `cases`. Case zero is the control for that
study and plan state. The control can have losses, work in force or a failed
calculation.

The registry lists demand addresses and leaf identities in their original
order. A leaf identifies its demand, expansion, sources and destinations.
`scopes` lists the forwarding scopes by kind and address. The integer at a
demand's position in `scope_of` selects its scope.

Each case's `readings` lists every reading. Names starting with `demand.`
follow the demand registry. Names starting with `leaf.` describe leaf
properties. Names starting with `delivery.` describe a leaf's delivery and
follow that same leaf registry. For example, `demand.delivered_units` has one
delivery count per demand, including zero counts. A `case.` reading is a
whole observation of the case, such as `fullest` or `selected_loads`.

- `"control"` means the column of case zero, which must supply its own values.
- `{"values": [...]}` gives the entire column in registry order. A whole case
  observation uses an array of length one. A column identical to the control
  uses the reference form. An optional column can contain an explicit
  `{"unavailable": "not_recorded"}` at a position.
- `{"unavailable": "not_recorded"}` means the reading was not recorded.
  `{"unavailable": "failed"}` marks every reading of a failed case. Its
  diagnostic is in `failed`. A missing reading key or column position is
  invalid. A value can also carry its own reason, such as
  `{"unavailable": "inapplicable"}` for a plan that does not apply.

A measured `case.selected_loads` lists the loads by forwarding scope in
registry order. `selected_cases` lists the measured cases in the study, in
index order. The reading covers all directions of every listed scope.
Each scope states its number of `nonzero_directions`. Omit a direction when
its load is zero and omit a link when both directions are zero. An empty
`loads` object records zero load throughout a measured scope. When there
is no measurement the reading says `not_recorded`.

For example, a study can assign the first demand to a domain and the second
to a mesh. These are excerpts from its registry and a later case, with two
demands and one leaf per demand.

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

The first leaf is excused by the case, so its offer is zero even though the
delivery reading has a request of five units. In an unfolded case,
`case["rows"][i]["offered_units"]` is the offer left after excusing traffic.
For a row with a delivery result, its nested `row["result"]["offered_units"]`
equals that result's request when the offer was recorded. Admission may
leave that nested offer null.
The two demand delivery totals come from case zero. The outer `values` array of
`case.selected_loads` has one item, the array of scope readings. Unfolding
leaves omitted zero directions out of those readings.

Every measured case has its own `totals` and `scopes`. The reader checks them
against the columns. The `q` and `rate_unit` of the answer give the physical
rate of each unit. The case retains its own consequences, causes and weight.
Ordered plans and directional evidence keep the order of the original
reading. Replay, capacity, scale and time answers have their separate shapes.
With the model and complete flows, the reader checks the total cost of a
single unpooled, lossless shortest-path leaf on the original metrics.
For other cases it checks bin order and delivered mass. The solver-to-writer
tests compare control references with dense measurements. The reader checks
consistency from the record and model without recalculating the placement.

Use the public reader to validate the input and unfold a case into ordinary
Python dictionaries and lists. Pass one element of `document["answers"]`
to `unfold_case`. Study and case positions are zero-based. In the example
below, `placement` is the name the model gives its question.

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

The unfolded object is detached from the checked document. Publishing and
hashing use the compact document.
