# NetLab-Model

**Which links fail together when a fibre duct is cut?** NetLab-Model reads and validates YAML network
models. It maps physical failures to network links and prepares questions for a solver.

Two data centres connect through two points of presence (PoPs). Each path can carry 100 Gb/s. DC1 needs
to send 80 Gb/s to DC2.

        PoP1
       /    \
    DC1      DC2
       \    /
        PoP2

Start by inspecting a single link failure in Python. Then model a duct shared by both paths and see why
one excavation can disconnect the two data centres.

## Install

With Python 3.11 or newer, run this in the environment you will use for the examples.

```sh
pip install netlab-model
```

Reading and writing YAML requires PyYAML with libyaml support.

## Check a single link cut

In an empty directory, save this as `dc.yaml`. The routing domain `wan` gives all four nodes the same
shortest-path forwarding policy. Both paths have equal cost, and rates and capacities default to Gb/s.

```yaml
# dc.yaml
network:
  nodes: {DC1: {}, PoP1: {}, PoP2: {}, DC2: {}}
  links:
    dc1-pop1: {ends: [DC1, PoP1], capacity: 100}
    dc1-pop2: {ends: [DC1, PoP2], capacity: 100}
    pop1-dc2: {ends: [PoP1, DC2], capacity: 100}
    pop2-dc2: {ends: [PoP2, DC2], capacity: 100}
domains: {wan: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  sync: {source: DC1, destination: DC2, rate: 80}
failures:
  fibre-cut: {links: dc1-pop1}
questions:
  fit: {type: placement, demands: sync, failures: fibre-cut}
```

Run this Python code in the same directory. `read_model` checks the YAML and rejects unknown link endpoints.
`ask` resolves the demand and failure cases for the `fit` question.

```python
from netlab_model import ask, read_model

model = read_model("dc.yaml")
request = ask(model, "fit")
(source,) = model.nodes.address(request.demands.source.targets)
(destination,) = model.nodes.address(request.demands.destination.targets)
(rate,) = request.demands.rate.decode([0])
cases = request.studies[0].cases
down = model.links.address(cases.links.targets_at(1))
print(f"{source} to {destination} demand is {rate} Gb/s")
print("Links down after the cut", ", ".join(down))
```

```text
DC1 to DC2 demand is 80 Gb/s
Links down after the cut dc1-pop1
```

Case 0 is the healthy network, and case 1 applies the cut. The 80 Gb/s is the demand in the prepared request.
A solver uses that request to work out how much traffic reaches DC2.

## Model a shared duct

Save this variant as `dc-duct.yaml`. The two links leaving DC1 use different fibre routes (`via`), each with
the same 3 km duct in its `segments` list, which follows the route end to end. The failure now names that
physical segment.

```yaml
# dc-duct.yaml
physical:
  West: {}
  Junction: {}
  North: {}
  South: {}
  duct: {ends: [West, Junction], length: 3}
  north: {ends: [Junction, North], length: 17}
  south: {ends: [Junction, South], length: 22}
  bypass: {ends: [West, South], length: 28}
  to-north: {segments: [duct, north]}
  to-south: {segments: [duct, south]}
network:
  nodes:
    DC1: {location: West}
    PoP1: {location: North}
    PoP2: {location: South}
    DC2: {}
  links:
    dc1-pop1: {ends: [DC1, PoP1], capacity: 100, via: to-north}
    dc1-pop2: {ends: [DC1, PoP2], capacity: 100, via: to-south}
    pop1-dc2: {ends: [PoP1, DC2], capacity: 100}
    pop2-dc2: {ends: [PoP2, DC2], capacity: 100}
domains: {wan: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  sync: {source: DC1, destination: DC2, rate: 80}
failures:
  excavation: {physical: duct}
questions:
  fit: {type: placement, demands: sync, failures: excavation}
```

```python
from netlab_model import ask, read_model

model = read_model("dc-duct.yaml")
cases = ask(model, "fit").studies[0].cases
print("Links down after the excavation", ", ".join(model.links.address(cases.links.targets_at(1))))
```

```text
Links down after the excavation dc1-pop1, dc1-pop2
```

## Calculate delivery with NetGraph

Install the optional static solver in the same environment.

```sh
pip install ngraph
```

`run` computes the settled forwarding for each case and places the demand on it. `attach` checks that the
result matches the request and lets you read delivery in Gb/s.

```python
from netlab_model import ask, attach, read_model
from ngraph.frontend import run

for filename, failure in [("dc.yaml", "One link down"), ("dc-duct.yaml", "Duct cut")]:
    model = read_model(filename)
    request = ask(model, "fit")
    study = attach(model, request, run(request)).studies[0]
    (healthy,) = study.value("delivered", 0)
    (after_cut,) = study.value("delivered", 1)
    print(f"{failure} — {healthy} Gb/s before, {after_cut} Gb/s after")
```

```text
One link down — 80 Gb/s before, 80 Gb/s after
Duct cut — 80 Gb/s before, 0 Gb/s after
```

With both paths up, equal-cost multipath forwarding (ECMP) sends 40 Gb/s over each. After routing converges on
a single surviving path, that path carries all 80 Gb/s. The duct cut leaves no path, even if you raise all four
capacities to 200 Gb/s. In `dc-duct.yaml`, change `dc1-pop2` to `via: bypass` and rerun the solver example.
The duct cut now leaves the PoP2 path in service and delivery returns to 80 Gb/s.

## Where to go next

- **Read time loss by interface.** In `netlab-answers/4` each load series
  records loss by direction or router, cause and priority. An empty loss
  series records zero over its coverage. Version 3 has no loss readings.
  [Answers documents](https://github.com/networmix/NetLab-Model/blob/v0.4.1/docs/results.md#answers-documents)

- Build models with reusable blueprints or add equipment costs. [Language reference](https://github.com/networmix/NetLab-Model/blob/v0.4.1/docs/language.md)
- Read delivery, loss and validation errors. [Results and outcomes](https://github.com/networmix/NetLab-Model/blob/v0.4.1/docs/results.md)
- [Read a placement result in capacity units](https://github.com/networmix/NetLab-Model/blob/v0.4.1/docs/parallel-links.md)
- Check which inputs the language supports. [Modelling limits](https://github.com/networmix/NetLab-Model/blob/v0.4.1/docs/limits.md)
- Solve static questions from the command line. [NetGraph](https://github.com/networmix/NetGraph/blob/v0.29.0/README.md)
- Measure service loss during routing convergence. [NetLab-Sim](https://github.com/networmix/NetLab-Sim/blob/v0.3.0/README.md)
- Build and run models as part of a study. [NetLab](https://github.com/networmix/NetLab/blob/v0.10.0/README.md)

## Development

From a checkout, create an environment and run the checks.

```sh
python -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
make check-ci
```
