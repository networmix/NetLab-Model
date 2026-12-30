# NetLab-Model

NetLab-Model is a Python library for describing networks in YAML. One model holds the nodes and links, the sites and
fibres they depend on, the routing, the traffic, the failures to consider and the questions to ask. The library checks
the model, works out which links and nodes each failure takes down, and turns a question into a request for a solver.
It does not route traffic itself: [NetGraph](https://github.com/networmix/NetGraph/blob/v0.30.0/README.md) solves
questions about the settled network, and
[NetLab-Sim](https://github.com/networmix/NetLab-Sim/blob/v0.4.0/README.md) simulates loss over time.

It is for engineers who write network models by hand and for programs that generate or read them.

The examples below use two data centres connected through two points of presence (PoPs). DC1 sends 80 Gb/s to DC2, and
each of the two paths can carry 100 Gb/s, so one path is enough when the other fails.

        PoP1
       /    \
    DC1      DC2
       \    /
        PoP2

The first model cuts one link. The second adds the fibre routes under the links and shows how a single excavation can
disconnect the two sites.

## Install

NetLab-Model needs Python 3.11 or newer.

```sh
python -m pip install netlab-model
```

It reads and writes YAML through libyaml, so the installed PyYAML must be built with libyaml support.

## Check a single link cut

Save this model as `dc.yaml` in an empty directory. Rates and capacities are in Gb/s, the default unit. The domain `wan`
makes all four nodes forward along shortest paths, and since no link states a metric, the two paths cost the same.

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

Run this code in the same directory. `read_model` checks the file and refuses a model with a mistake in it, such as a
link to a node that does not exist, giving the line and column. `ask` prepares the question `fit`: it finds the demands
and works out the cases to solve.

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

Case 0 is the healthy network and case 1 is the cut. The request only states the problem: 80 Gb/s is what DC1 wants to
send, and a solver computes how much of it arrives.

## Model a shared duct

The two links that leave DC1 may look independent and still share a trench. In the next model, their fibre routes both
start with the same 3 km duct. The `physical` section describes the places and fibres, with the `segments` of each route
listed from end to end. A node stands at its `location`, and a link runs over the route named in `via`. The failure now
names the duct. Save this variant as `dc-duct.yaml`.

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

The failure names only the duct, and the library finds the two links from the routes they use.

## Calculate delivery with NetGraph

NetGraph solves the request. Install it in the same environment.

```sh
python -m pip install ngraph
```

`run` computes the forwarding of each case after routing has converged and places the demand on it. `attach` checks that
the result belongs to the request and gives the delivered traffic in Gb/s.

```python
from netlab_model import ask, attach, read_model
from ngraph.frontend import run

for filename, failure in [("dc.yaml", "One link down"), ("dc-duct.yaml", "Duct cut")]:
    model = read_model(filename)
    request = ask(model, "fit")
    study = attach(model, request, run(request)).studies[0]
    (healthy,) = study.value("delivered", 0)
    (after_cut,) = study.value("delivered", 1)
    print(f"{failure}: {healthy} Gb/s before, {after_cut} Gb/s after")
```

```text
One link down: 80 Gb/s before, 80 Gb/s after
Duct cut: 80 Gb/s before, 0 Gb/s after
```

While both paths are up, equal-cost multipath routing (ECMP) sends 40 Gb/s over each. When one link is down, the other
path carries all 80 Gb/s. The duct cut leaves no path, so faster links would not help: with all four at 200 Gb/s the
result is still 0. What helps is a separate fibre. The model already has one, `bypass`: change `dc1-pop2` to
`via: bypass` and run the example again, and all 80 Gb/s arrive after the duct cut.

## Where to go next

- The [language reference](https://github.com/networmix/NetLab-Model/blob/v0.5.0/docs/language.md) describes every
  section of a model, including blueprints for repeated structure, maintenance, questions about time and equipment cost.
- [Results and outcomes](https://github.com/networmix/NetLab-Model/blob/v0.5.0/docs/results.md) covers the Python calls,
  the tables of a model, the contents of an answer and the errors a call can raise.
- [Read a placement result in capacity units](https://github.com/networmix/NetLab-Model/blob/v0.5.0/docs/parallel-links.md)
  works through the output of the NetGraph command line for a small network with parallel links.
- [Known modelling limits](https://github.com/networmix/NetLab-Model/blob/v0.5.0/docs/limits.md) lists what the language
  cannot express or refuses, and what to write instead.

[NetLab-TopoGen](https://github.com/networmix/NetLab-TopoGen/blob/v0.11.0/README.md) generates models from sites and
fibre routes, and [NetLab](https://github.com/networmix/NetLab/blob/v0.12.0/README.md) builds, runs and compares models
as part of a study.

## Development

From a checkout, create an environment and run the checks.

```sh
python -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
make check-ci
```
