# NetLab-Model

NetLab-Model reads, checks and writes network models in the NetLab modelling language, and asks the questions a
model states. A model is one YAML file, with optional library files of blueprints and components. It describes the
network's nodes and links, the physical world they run over, domains, traffic demands, failures, questions and
bounds on questions. Tools that read, build or write such models use this library.

## Install

With Python 3.11 or newer, run the following from a checkout of this repository.

```sh
python -m pip install .
```

Reading YAML model, library and result files and writing model YAML require PyYAML built with libyaml.

The library reads, checks, writes and stores models. It also computes equipment costs and walks recorded
forwarding tables for replay. To solve static questions, including the example below, install NetGraph
(`python -m pip install ngraph`). NetLab-Sim runs time questions.

## A first model

Three nodes, two parallel links from `A` to `B` and one from `B` to `C`, and 9 Gb/s of traffic from `A` to `C`:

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

To answer the question with NetGraph, run:

```sh
ngraph run three_node.yaml --results -
```

In the JSON output, `answers[0].result.studies[0].cases[0].demands` contains this record for the healthy network.

```json
{"demand":"ac","offered_units":18432,"delivered_units":16384,"lost_capacity_units":2048,"lost_path_units":0,"excused_units":0}
```

Each count is in units of the answer's `q`, here `"1/2048"` Gb/s. The equal split over the two A–B links admits
4 Gb/s on each, so 8 Gb/s are delivered and 1 Gb/s is lost to capacity. In Python, use
`ngraph.frontend.run(request)` and pass its result to `attach(model, request, result)` to read the answer.

## Where to read next

- [The language reference](https://github.com/networmix/NetLab-Model/blob/v0.3.0/docs/language.md): every section and field, with a small model for each part.
- [Results and outcomes](https://github.com/networmix/NetLab-Model/blob/v0.3.0/docs/results.md): what each question returns, how to read the model's tables, and the
  refusals.
- [Known modelling limits](https://github.com/networmix/NetLab-Model/blob/v0.3.0/docs/limits.md) describes unsupported inputs and alternatives.

## Development

Run `make check-ci` in a development environment at `.venv`:
`python -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'`.
