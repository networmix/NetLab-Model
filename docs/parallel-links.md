# Read a placement result in capacity units

A placement question shows how much of a demand the selected forwarding can deliver.
For setup, see [Install](../README.md#install) and [Calculate delivery with NetGraph](../README.md#calculate-delivery-with-netgraph).

Save this as `three_node.yaml`. Two parallel links connect `A` to `B`, and one connects `B` to `C`.
The demand from `A` to `C` is 9 Gb/s.

```yaml
# three_node.yaml
network:
  nodes: {A: {}, B: {}, C: {}}
  links:
    ab-small: {ends: [A, B], capacity: 4}
    ab-large: {ends: [A, B], capacity: 6}
    bc: {ends: [B, C], capacity: 8}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  ac: {source: A, destination: C, rate: 9}
questions:
  fit: {type: placement, demands: ac}
```

```python
from netlab_model import ask, read_model

model = read_model("three_node.yaml")
request = ask(model, "fit")
print(model.demands.address(request.demands.rows), request.demands.rate.decode([0]))
```

```text
['ac'] [9]
```

Run the NetGraph CLI to solve the placement question.

```sh
ngraph run three_node.yaml --results -
```

The JSON output gives the unit size in `answers[0].q` and the healthy case's demand records in
`answers[0].result.studies[0].cases[0].demands`. Here are those two fields together.

```json
{
  "q": "1/2048",
  "demands": [
    {"demand":"ac","offered_units":18432,"delivered_units":16384,"lost_capacity_units":2048,"lost_path_units":0,"excused_units":0}
  ]
}
```

Multiply each count by `q` in Gb/s to get the rate. Every A–C path crosses B–C, so its 8 Gb/s capacity
limits delivery under any split. With equal splitting, 4 Gb/s travels over each A–B link. The remaining
1 Gb/s is lost to capacity.
