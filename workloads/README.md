# Fabric and dependency workloads

Generate the two YAML spellings of the fabric and the dependency chains into a
scratch directory.

```sh
.venv/bin/python -B workloads/generate.py "$scratch"
```

`sizes.json` gives the generator parameters. The compact spelling writes
one counted pod and one access-link declaration. The fragmented spelling
writes one access-link record per rack. The leaf addresses and physical
wiring agree. The access-link member addresses differ.

For each pod there are `racks × aggs × copies` access wires and
`aggs × spines` backbone wires. The large fabric has 100,459 node rows and
1,000,000 wires. The appended conditional records add four rack-to-aggregation
wires and two aggregation-to-spine wires. The single demand runs from the
first pod's first rack to the last pod's first aggregation device.

| Row | Public path |
| --- | --- |
| `blocks`, `records` | Read one YAML spelling. |
| `stored` | Read the chosen fabric spelling from YAML or an archive, then run the first selection. |
| `rule` | Read the compact fabric and the range rule. It sets metric 7 on the access wires in pods 1–125. |
| `range` | Read the compact fabric with the range rule, then select by metric. |
| `odd` | Read the compact fabric with the counting rule, then select the odd-rack wires by metric. |
| `selection` | Select the 3,168 access wires of pod 1 from a previously read model. |
| `conditional` | Read the compact fabric with three rules and two deferred link records. |
| `chain-1`, `chain-10`, `chain-40`, `chain-160` | Read a chain alternating a tag writer, a grouped column and a conditional end. |
| `wide-N-one`, `wide-N-per-pod` | Read N independent conditional link records with one range rule or one rule per pod. N is 2, 8, 32 or 128. Both spellings produce the same four added wires per pod on the large fabric. |

With a shared heavy-slot script, verify identities before measuring.

```sh
workloads/run.sh "$heavy_script" campaign "$scratch" range --verify
workloads/run.sh "$heavy_script" campaign "$scratch" range
workloads/run.sh "$heavy_script" campaign "$scratch" records --reference "$reference_src" --verify
workloads/run.sh "$heavy_script" campaign "$scratch" records --reference "$reference_src"
```

The reference argument is the source directory of a frozen installation or
checkout using the same interpreter and dependencies. Each timing sample uses a
fresh process. With a reference, the runner alternates reference and candidate
five times, then takes one more reference sample. It prints the median time and
maximum absolute process RSS of the first five samples per side, plus load,
swap counters and power around each sample on macOS. The caller is responsible
for qualifying the timing window. Set `--size small` or `--size medium` for the
fabric rows other than the pinned large range rule.

The worker times the public call shown in the table. Import, fixture generation,
the selection query's YAML parsing, identity checks and host-state recording
are outside the timed interval. The selection-only row also excludes the read
of its input model. `--profile FILE --repeats 1` produces a separate cProfile
capture. Profiled timings are diagnostic. Use the `--gc-off` option in a separate
campaign to measure with the cyclic collector disabled.

The independent oracle in `measure.py` derives member and endpoint addresses
from the generator dimensions. It hashes three tab-separated UTF-8 addresses
per line, with a trailing newline, in address order. Use the `oracle` command
to print the expected hash for a row. `rule.yaml` retains the counting-form
variant, whose expected identities are the `odd` oracle.

### Stored fabric

```sh
workloads/run.sh "$heavy_script" campaign "$scratch" stored --spelling blocks
workloads/run.sh "$heavy_script" campaign "$scratch" stored --spelling records
```

Each campaign saves one archive outside the timed interval. It verifies
that the same pod-1 selection produces the expected link addresses and
endpoints from both the YAML and the archive. The runner prints both file
sizes, then alternates fresh processes for YAML read plus selection and
archive load plus selection. It prints median times and peak process RSS.
Use `--verify` to run the checks on their own. With a reference source, the
runner prepares and measures each source's own archive.

## Holding at a million links

`holding.py` reads the counted holding fabric from records. Each pod gives
four holder links and four held links. The default 125,000 pods give one
million link rows. Each invocation takes one sample in a fresh process.

```sh
.venv/bin/python -B workloads/holding.py read
.venv/bin/python -B workloads/holding.py equal
.venv/bin/python -B workloads/holding.py write
.venv/bin/python -B workloads/holding.py order --pods 100000
```

For a timing campaign, run the series inside the shared heavy slot with
the collector enabled and again with `--gc-off`. A short growth control
uses `--pods 1024` and `--pods 2048`. Equality builds two independent
models before timing their first comparison. The write sample builds a
fresh model outside the timed interval. The oracle checks the assignments,
endpoints and capacities after the stop time. Peak RSS includes the models
built for the operation.
The order workload gives each holder two held links and assigns one
capacity by rule. It checks both children, their parent and the
three capacities after timing.

## Checking a large model build

Run the following command from the repository root with the study network in JSON.
The input is external to this repository.

```sh
.venv/bin/python -m workloads.build_values /path/to/study.model.json
```

The check covers the full network and subsets keeping every 7th and every 23rd corridor
with their segments, access lines and junctions. It drops rules for discarded carriers.
It compares the first document read, the SHA-256 of the UTF-8 YAML, the document and
view digests, and each stored model field, including the place table and the codes that
refer to it. It also reads the full file through `read_model` and compares its document,
written text and view to those of the mapping. The expected hashes are in
[build_values.json](build_values.json).

[The compact input tests](../tests/test_flat_records.py) compare generated data with the
same text read as a marked `Document`, including each file coordinate, the stored model
after a round trip, and the order and places of refusals.

The [case corpus](../tests/test_build_corpus.py) runs in pytest. Each row of
[build-outcomes.json](../tests/data/build-outcomes.json) starts with the outcome of the
source text, including YAML positions. The remaining entries cover the producer's mapping
and its edits in generator order. For values refused by the reader, independent Python
fixtures exercise the producer. Checksums include the complete ordered refusals on a
failed read or build. Every model that builds must write successfully. Compare a changed outcome to the intended model or diagnostic
before updating an expectation.

## Physical chains and circuits

`physical.py` measures one complete records read in a fresh process.
It covers one long chain, many ten-segment chains, and links that each use four
carriers. A separate chain uses segments of unknown ends. It checks endpoints,
carrier rows, lengths and capacities after timing.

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

For growth, measure each shape at one quarter, one half and all of its
listed size. Run serial fresh processes inside the shared heavy slot.
Add `--gc-off` to measure with the cyclic collector disabled.
In the refinement workload, each link names the same duct and its two devices
identify one distinct rail.
The course workloads cover many routes made of four short courses, one route
made of many short courses, and many routes that share one long course. In the
shared workload both the number of routes and the length of the course grow.
The children workload puts `n` ports under one route of `n + 2` segments,
beside one rule on a device. Every port reads the ends of its route, and the
route reads every segment. Both the number of ports and the number of segments
grow.

# Rule growth

`python workloads/rule_growth.py` measures computed workloads against
their stated-record forms. The script checks each model against the same
hand-derived addresses, references or tag values. Use `--sizes`,
`--repeat` or `--workload` to select the runs.
The `--workload literal-dependencies` row uses a writer and a reader for
each literal name.
The `--workload family-dependencies` row uses a writer and a reader over
`site[k]/**` for each member of one counted family. It checks every site
and its two leaf devices and defaults to 1,000, 2,000 and 4,000 sites.
The `blueprint-sites` row tags named instances of one blueprint. The
`two-halves` row tags two disjoint halves of one counted link family and
defaults to 20,000, 40,000 and 80,000 links.
The `link-family-with-traffic` and `node-family-with-traffic` rows measure
one family-wide rule beside a demand and a question, at the same three
sizes.
The `routing-forwarding` row compares one forwarding policy set by a rule on a counted domain family with
the same policy stated on the family.
The `--workload link-equipment` row gives each named link a `hardware` map by a rule of its own, against the
same maps stated on the links. It defaults to 1,000, 2,000 and 4,000 links.

## Domain containment

`domains.py` times a complete read of the counted fabric with its metric rule.
Each pod domain names the pod and holds one failure domain per rack.
Verification checks all four relations against the fabric's known row ranks
after the timed call.

Run each shape at 63, 125 and 250 pods in serial fresh processes inside
the shared heavy slot. The plain shape reads the same network and rule.

```sh
.venv/bin/python -B workloads/domains.py plain 250
.venv/bin/python -B workloads/domains.py domains 250
```

## Digest of the detailed view

`view-blocks` and `view-records` read the large fabric with the counting
rule in `rule.yaml`. Each sample checks the digest against the pin for that
spelling. Only `view_digest(model)` is timed. Peak RSS includes the model.

```sh
workloads/run.sh "$heavy_script" campaign "$scratch" view-blocks
workloads/run.sh "$heavy_script" campaign "$scratch" view-records
workloads/run.sh "$heavy_script" campaign "$scratch" view-domains-125
```

The domain growth rows use 63, 125 and 250 pods. Each pod has a routing
domain naming its node holder, with a held failure domain naming each
rack. All rows use the large fabric's per-pod dimensions and check the
result against the corresponding view digest.

## Routing pairs and routers

`routing.py` reads the same fabric with domains in one process and times
decoding both pair columns and their reason over every wire. The timed
interval also walks the router relation. The check compares each access
wire's pair with its pod, every backbone wire with its unresolved reason,
and each pod's router addresses with the aggregation and rack devices.

```sh
.venv/bin/python -B workloads/routing.py 63
.venv/bin/python -B workloads/routing.py 125
.venv/bin/python -B workloads/routing.py 250
```

Add `--meetings` to walk the meeting relation for the same fabric after
reading its pairs. The shape has one routing domain per pod and no
meetings or exchanges.
