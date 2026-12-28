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
registry order. The reading covers all wire directions of every listed
scope. An omitted direction within a measured scope carries zero. With
no measurement the reading explicitly says it was not recorded.

Every measured case has its own `totals` and `scopes`. The reader checks them
against the columns. The `q` and `rate_unit` of the answer give the physical
rate of each unit. The case retains its own consequences, causes and weight.
Ordered plans and directional evidence keep the order of the original
reading. Replay, capacity, scale and time answers have their separate shapes.

Use the public reader to validate the input and unfold a case into ordinary
Python dictionaries and lists. Study and case positions are zero-based.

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
