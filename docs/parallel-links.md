# Read a placement result in capacity units

A placement question asks how much of each demand the network delivers. NetGraph answers it in whole units of
a quantum `q`, so a count in its JSON output becomes a rate when it is multiplied by `q`. This page reads one
such answer. The README covers [installation](../README.md#install) and shows how to
[read delivery in Python](../README.md#calculate-delivery-with-netgraph), where the rates come out in Gb/s.

Save the model below as `three_node.yaml`. Two parallel links of different capacity connect `A` to `B`, one
link connects `B` to `C`, and the demand from `A` to `C` is 9 Gb/s.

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

Python shows the demand as the question reads it:

```python
from netlab_model import ask, read_model

model = read_model("three_node.yaml")
request = ask(model, "fit")
print(model.demands.address(request.demands.rows), request.demands.rate.decode([0]))
```

```text
['ac'] [9]
```

The NetGraph command solves the question and, with `--results -`, prints the answer as JSON:

```sh
ngraph run three_node.yaml --results -
```

The quantum is in `answers[0].q`, in the model's rate unit, which is Gb/s here. Read the control's demand
rows with `netlab_model.unfold_case(document["answers"][0], 0, 0)["demands"]`. Together the quantum and the
resolved demand rows give this result.

```json
{
  "q": "1/2048",
  "demands": [
    {"demand":"ac","offered_units":18432,"delivered_units":16384,"lost_capacity_units":2048,"lost_path_units":0,"excused_units":0}
  ]
}
```

The demand offers 18432 / 2048 = 9 Gb/s, of which 16384 / 2048 = 8 Gb/s arrive and 1 Gb/s is lost for lack of
capacity. All traffic from `A` to `C` crosses `bc`, so its 8 Gb/s is the most that any split over the parallel
links could deliver. Shortest-path routing splits the traffic equally between them, because their metrics are
equal, and each carries 4 Gb/s.
