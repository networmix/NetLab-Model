# Fabric and dependency workloads

These scripts measure how long the package takes to read, build, select from and digest large models, and check each
result against addresses and values derived without it. Run them from the repository root with the development
environment in `.venv`, and take a timing series inside the shared heavy slot of the host, one process at a time.

`measure.py`, started through `run.sh`, compares two versions of the package on a fabric. The other scripts take one
sample or series of a single subject and print it as JSON or CSV. All but `rule_growth.py` also print the peak memory of
the process.

## The fabric

```sh
.venv/bin/python -B workloads/generate.py "$scratch"
```

This writes the fabrics and the dependency chains to the directory `scratch`. [sizes.json](sizes.json) gives the
dimensions of the small, medium and large fabric. Each pod has `racks × aggs × copies` access wires and
`aggs × spines` backbone wires, so the large fabric has 1,000,000 wires and 100,459 node rows. Its one demand runs from
the first rack of the first pod to the first aggregation device of the last.

Every fabric has two spellings. The compact one (`blocks`) writes one counted pod with one access link, and the
fragmented one (`records`) writes an access link for each rack. Both give the same devices and wiring, but different
addresses of the access links.

## Campaigns

`run.sh` takes a Bash script that runs its arguments in a shared job slot, here `heavy_script`, and then the command, the
directory and the row to measure. It reads the state of the host with macOS tools, so it runs on macOS only. Check the
results with `--verify` before measuring:

```sh
workloads/run.sh "$heavy_script" campaign "$scratch" range --verify
workloads/run.sh "$heavy_script" campaign "$scratch" range
workloads/run.sh "$heavy_script" campaign "$scratch" records --reference "$reference_src" --verify
workloads/run.sh "$heavy_script" campaign "$scratch" records --reference "$reference_src"
```

| Row | What is timed |
| --- | --- |
| `blocks`, `records` | reading one spelling |
| `stored` | reading a fabric from YAML or loading it from an archive, then the first selection |
| `rule` | reading the compact fabric with the [range rule](range-rule.yaml), which sets metric 7 on the access wires of pods 1–125 |
| `range` | the same reading, then a selection by that metric |
| `odd` | reading the compact fabric with the [counting rule](rule.yaml), then a selection of the odd racks' wires by metric |
| `selection` | selecting the access wires of pod 1, 3,168 on the large fabric, from a model that is already read |
| `conditional` | reading the compact fabric with three rules and two link records whose ends wait for them. They add four access and two backbone wires |
| `chain-1`, `chain-10`, `chain-40`, `chain-160` | reading a chain in which a rule that sets a tag, a grouped column and an end with a condition alternate |
| `wide-N-one`, `wide-N-per-pod` | reading N independent link records with a condition (N is 2, 8, 32 or 128) and one rule over all pods or one for each. Both add the same wires, one for each aggregation device of a pod |
| `view-blocks`, `view-records` | `view_digest(model)` of either spelling with the counting rule |
| `view-domains-63`, `view-domains-125`, `view-domains-250` | `view_digest(model)` of that many pods with the counting rule and the domains [described below](#domain-containment) |

`--reference` names the source directory of another version, a checkout or an installation, that uses the same
interpreter and dependencies. The runner then alternates five samples of each side, or the number given with
`--repeats`, and ends with one more of the reference. Every sample is a fresh process. The output has each sample with
the load, swap counters and power source of the host before and after it, and for each side the median time and the
largest peak memory of its first samples. Whether the host was quiet enough is for the reader of these figures to judge.

`--size small` and `--size medium` choose a smaller fabric. The rows `range`, `rule` and `view-*` need the large one, and a
`wide-*` row at least as many pods as its N. `--gc-off` measures without the cyclic garbage collector and belongs in a
campaign of its own. `--profile FILE --repeats 1` writes a cProfile capture, whose times are not comparable with others.

The time excludes imports, generating the files, parsing the selection and the checks, and for `selection` and `view-*`
also reading the model.

The expected results are computed in `measure.py` from the dimensions alone. For the links of a row it hashes a line for
each with the address and both ends, in address order. The command `oracle` in place of `campaign` prints that hash.
The digests of the `view-*` rows are fixed values in the script.

### Stored fabric

```sh
workloads/run.sh "$heavy_script" campaign "$scratch" stored --spelling blocks
workloads/run.sh "$heavy_script" campaign "$scratch" stored --spelling records
```

Such a campaign first saves an archive, prints its size and that of the YAML, and checks that a selection of pod 1 gives
the same links and ends from both. It then alternates samples that read the YAML with samples that load the archive. With
`--reference`, each version saves and loads its own archive.

## Holding at a million links

`holding.py` takes one sample on links that hold links. Each pod has four holders with one held link each, so the default
of 125,000 pods gives a million links.

```sh
.venv/bin/python -B workloads/holding.py read
.venv/bin/python -B workloads/holding.py equal
.venv/bin/python -B workloads/holding.py write
.venv/bin/python -B workloads/holding.py order --pods 100000
```

`equal` times the first comparison of two models that were built separately, and `write` the writing of a new model. In
`order`, each pod has one holder with two held links, one of which takes its capacity from a rule. Peak memory includes
the models that the operation needs. Add `--gc-off` for a second series, and compare 1,024 with 2,048 pods for a quick
look at growth.

## Checking model builds in pytest

[The compact input tests](../tests/test_flat_records.py) compare generated data with the same text read as a marked
`Document`: every file coordinate, the stored model after a round trip, and the order and places of refusals.

[The case corpus](../tests/test_build_corpus.py) builds each case from its text, from the producer's mapping and from
edits of that mapping, and compares the outcomes with [build-outcomes.json](../tests/data/build-outcomes.json). The first
entry of a case is the outcome of the text, with its YAML positions, and the others follow the order in which the edits
are generated. Values that the reader refuses are Python fixtures. The checksum of a failed read or build covers all its
refusals in order, and every model that builds must also be written. When an outcome changes, compare it with the
intended model or diagnostic before updating the file.

## Physical chains and circuits

`physical.py` reads one model of the physical network and checks its ends, carriers, lengths and capacities.

```sh
.venv/bin/python -B workloads/physical.py one 10000
.venv/bin/python -B workloads/physical.py many 1000
.venv/bin/python -B workloads/physical.py unknown 10000
.venv/bin/python -B workloads/physical.py circuits 100000
.venv/bin/python -B workloads/physical.py refinement 2400
.venv/bin/python -B workloads/physical.py course-many 800
.venv/bin/python -B workloads/physical.py course-one 2000
.venv/bin/python -B workloads/physical.py course-shared 4800
.venv/bin/python -B workloads/physical.py children 2000
```

| Shape | The number n is |
| --- | --- |
| `one` | the segments of one chain |
| `many` | the chains of ten segments |
| `unknown` | the segments of one chain whose lengths are not known |
| `circuits` | the links, each over the same four carriers |
| `refinement` | the links, each over its own rail of one duct |
| `course-many` | the routes, each of four courses with three segments |
| `course-one` | the courses of three segments in one route |
| `course-shared` | the routes and also the segments of the one course that they share |
| `children` | the ports under one route and also its segments, less two. Every port reads the ends of the route |

To see how the time grows, measure a quarter, a half and all of the listed size. `--gc-off` works as above.

## Rule growth

`rule_growth.py` builds models that rules, groups or parameters compute, and the same models written as records, and
prints the time of both. Each result is checked against the same expected values.

```sh
.venv/bin/python -B workloads/rule_growth.py
.venv/bin/python -B workloads/rule_growth.py --workload keyed-blueprint-groups --sizes 8 --repeat 1
.venv/bin/python -B workloads/rule_growth.py --workload family-dependencies --sizes 8 --repeat 1
```

Without `--workload` it runs all workloads except `literal-dependencies` and `family-dependencies`, which have to be named.
`--sizes` replaces the sizes of a workload and `--repeat` the three samples at each. These workloads need a word of
explanation; the others are described by their names:

| Workload | Computed form |
| --- | --- |
| `keyed-blueprint-groups` | the blueprint of each site creates the rack that the zone of the site names |
| `literal-dependencies` | for each literal name, a rule that writes and a rule that reads |
| `family-dependencies` | the same for each member of one counted family, over `site[k]/**` |
| `blueprint-sites` | rules set a tag on named instances of one blueprint |
| `two-halves` | two rules set a tag on the halves of one counted link family |
| `link-family-with-traffic`, `node-family-with-traffic` | one rule over a family beside a demand and a question |
| `routing-forwarding` | a rule sets the forwarding of a counted domain family |
| `link-equipment` | a rule for each named link sets its `hardware` map |

## Domain containment

`domains.py` builds the fabric with the counting rule, as `plain` or with `domains`: a routing domain for each pod and in it
a failure domain for each rack. The [member keys](../docs/language.md#2-records-families-and-blueprints) `pod[$p]` and
`rack[$r]` take the indices from `fab/pod[$p]/rack[$r]`. The script then checks which nodes, links, physical elements and
domains each domain contains. Use 63, 125 and 250 pods in separate processes for a series.

```sh
.venv/bin/python -B workloads/domains.py plain 250
.venv/bin/python -B workloads/domains.py domains 250
```

## Routing pairs and routers

`routing.py` builds the same fabric with domains, then times reading the routing pair of every wire with its reason and
the routers of every domain. Both ends of an access wire belong to the domain of its pod. A spine has no routing domain,
so a backbone wire has no pair and its reason is `unresolved-end`.

```sh
.venv/bin/python -B workloads/routing.py 63
.venv/bin/python -B workloads/routing.py 125
.venv/bin/python -B workloads/routing.py 250
```
